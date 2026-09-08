"""
evaluator/orchestrator/campaign_runner.py
==========================================
Main orchestrator that wires all FGS stages together.
"""

import asyncio
import logging
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Dict, Any, List, Optional, Callable

from evaluator.topology.analyzer import TopologyAnalyzer
from evaluator.generator.generator_agent import FaultGeneratorAgent
from evaluator.generator.fault_library_db import FaultLibraryDB
from evaluator.generator.scenario_builder import FaultScenario
from evaluator.injector.injector_agent import FaultInjectorAgent
from evaluator.evaluator.evaluator_agent import EvaluatorAgent
from evaluator.fgs_db import get_fgs_db
from net_lab_mcp_server import eveng_credential_context

logger = logging.getLogger(__name__)


class CampaignPausedForVerification(RuntimeError):
    """Injection completed; an external durable controller must decide next steps."""

    def __init__(self, transcript: str, commands: list[str]) -> None:
        super().__init__("Campaign is awaiting post-injection human verification")
        self.transcript = transcript
        self.commands = commands


@dataclass
class CampaignStatus:
    campaign_id: str
    stage: str = "idle"           # idle | analyzing | generating | injecting | waiting_human | running_agent | evaluating | done | error
    message: str = ""
    scenario_id: Optional[str] = None
    run_id: Optional[str] = None
    eval_id: Optional[str] = None
    overall_score: Optional[float] = None
    grade: Optional[str] = None
    verdict: Optional[str] = None
    error: Optional[str] = None


@dataclass
class CampaignResult:
    campaign_id: str
    scenario_id: str
    run_id: str
    eval_id: str
    overall_score: float
    grade: str
    verdict: str
    eval_data: Dict[str, Any] = field(default_factory=dict)
    scenario_data: Dict[str, Any] = field(default_factory=dict)
    run_data: Dict[str, Any] = field(default_factory=dict)
    rollback_succeeded: Optional[bool] = None
    rollback_transcript: str = ""


class CampaignRunner:
    def __init__(
        self,
        generator_llm,
        evaluator_llm,
        human_in_the_loop: bool = True,
        human_trigger_event: Optional[threading.Event] = None,
        status_callback: Optional[Callable[[CampaignStatus], None]] = None,
    ):
        self.fault_library = FaultLibraryDB()
        self.topology_analyzer = TopologyAnalyzer(llm=generator_llm)
        self.fault_generator = FaultGeneratorAgent(generator_llm, self.fault_library)
        # Store the injector LLM so FaultInjectorAgent can use the same model
        # that was selected in the UI rather than re-resolving the default.
        self.injector_llm = generator_llm
        self.evaluator = EvaluatorAgent(evaluator_llm)
        self.fault_injector_agent: Optional["FaultInjectorAgent"] = None
        self.human_in_the_loop = human_in_the_loop
        # Use threading.Event so it can be set from any thread (including the
        # Streamlit main thread) and awaited inside this runner's own event loop.
        self.human_trigger_event: threading.Event = human_trigger_event or threading.Event()
        self.status_callback = status_callback

    def _update_status(self, status: CampaignStatus):
        if self.status_callback:
            self.status_callback(status)
        logger.info(f"[Campaign {status.campaign_id}] {status.stage}: {status.message}")

    async def prepare_campaign(
        self,
        campaign_id: str,
        *,
        lab_path: Optional[str] = None,
        image_path: Optional[str] = None,
        fault_hint: Optional[str] = None,
        additional_context: Optional[str] = None,
        eveng_credentials: Optional[Dict[str, Any]] = None,
    ) -> FaultScenario:
        """Analyze topology and persist a proposal without injecting a fault."""
        if not lab_path and not image_path:
            raise ValueError("A lab path or topology image is required")
        status = CampaignStatus(campaign_id=campaign_id)
        status.stage = "analyzing"
        status.message = "Analyzing topology..."
        self._update_status(status)
        with eveng_credential_context(eveng_credentials):
            graph = (
                await self.topology_analyzer.analyze_from_image(image_path)
                if image_path
                else await self.topology_analyzer.analyze_from_eveng(lab_path)
            )
            status.stage = "generating"
            status.message = "LLM generating fault intent..."
            self._update_status(status)
            scenario = await self.fault_generator.generate(
                graph, campaign_id, fault_hint, additional_context
            )
        scenario.campaign_id = campaign_id
        scenario.lab_path = lab_path or image_path
        scenario_id = await (await get_fgs_db()).save_scenario(scenario.to_dict())
        scenario.scenario_id = scenario_id
        status.stage = "awaiting_injection_approval"
        status.scenario_id = scenario_id
        status.message = (
            f"Fault proposal ready: {scenario.fault_type} on {scenario.device}"
        )
        self._update_status(status)
        return scenario

    async def execute_prepared_campaign(
        self,
        campaign_id: str,
        scenario_id: str,
        *,
        agent_service,
        session_id: str,
        authz: Any,
        campaign_owner: str,
        additional_context: Optional[str] = None,
        auto_rollback: bool = True,
        model_key: Optional[str] = None,
        eveng_credentials: Optional[Dict[str, Any]] = None,
        pause_after_injection: bool = False,
        resume_after_injection: bool = False,
    ) -> CampaignResult:
        """Execute one approved proposal and guarantee a rollback attempt."""
        if not auto_rollback:
            raise ValueError("NOC-managed FGS execution currently requires automatic rollback")
        fgs_db = await get_fgs_db()
        scenario_data = await fgs_db.get_scenario(scenario_id)
        if not scenario_data or scenario_data.get("campaign_id") != campaign_id:
            raise ValueError("Prepared FGS scenario was not found for this campaign")
        scenario = FaultScenario.from_dict(scenario_data)
        status = CampaignStatus(campaign_id=campaign_id, scenario_id=scenario_id)
        injector = FaultInjectorAgent(
            agent_service=agent_service, authz=authz,
            campaign_id=campaign_id, model_key=model_key,
        )
        injection_attempted = bool(resume_after_injection)
        defer_rollback = False
        rollback_succeeded: Optional[bool] = None
        rollback_transcript = ""
        result: Optional[CampaignResult] = None
        try:
          with eveng_credential_context(eveng_credentials):
            if not resume_after_injection:
                status.stage = "injecting"
                status.message = f"Injecting approved fault on {scenario.device}..."
                self._update_status(status)
                # From this point onward a tool may have changed the device even if
                # the injector later returns malformed output or raises.
                injection_attempted = True
                success, transcript, commands_used = await injector.execute(scenario)
                if not success:
                    raise RuntimeError(f"Fault injection failed: {transcript}")
                scenario.injection_commands = commands_used
                await fgs_db.update_scenario_execution(
                    scenario_id,
                    injection_commands=commands_used,
                    injected_at=datetime.now(timezone.utc).isoformat(),
                )
                if pause_after_injection:
                    defer_rollback = True
                    status.stage = "awaiting_post_injection_verification"
                    status.message = "Fault injected; awaiting authorized human verification"
                    self._update_status(status)
                    raise CampaignPausedForVerification(transcript, commands_used)

            status.stage = "running_agent"
            status.message = "NOC agent is investigating the injected fault..."
            self._update_status(status)
            started_at = datetime.now(timezone.utc).isoformat()
            prompt = scenario.noc_task_prompt
            if additional_context:
                prompt += f"\n\n[Campaign context: {additional_context}]"
            noc_output = await agent_service.process_message(
                message=prompt,
                session_id=session_id,
                authz=authz,
            )
            ended_at = datetime.now(timezone.utc).isoformat()
            run_id = await fgs_db.save_campaign_run({
                "campaign_id": campaign_id,
                "scenario_id": scenario_id,
                "session_id": session_id,
                "noc_task_input": scenario.noc_task_prompt,
                "noc_output": str(noc_output),
                "noc_tool_trace": [],
                "noc_confidence": 0.0,
                "started_at": started_at,
                "ended_at": ended_at,
                "owner": campaign_owner,
            })
            status.run_id = run_id

            status.stage = "evaluating"
            status.message = "Evaluating NOC agent performance..."
            self._update_status(status)
            run_data = await fgs_db.get_campaign_run(run_id)
            current_scenario = await fgs_db.get_scenario(scenario_id)
            eval_scores = await self.evaluator.evaluate(
                current_scenario, run_data, additional_context
            )
            eval_id = await fgs_db.save_evaluation({
                "run_id": run_id,
                "scenario_id": scenario_id,
                **eval_scores,
            })
            status.eval_id = eval_id
            status.overall_score = eval_scores["overall_score"]
            status.grade = eval_scores["grade"]
            status.verdict = eval_scores["verdict"]
            result = CampaignResult(
                campaign_id=campaign_id,
                scenario_id=scenario_id,
                run_id=run_id,
                eval_id=eval_id,
                overall_score=eval_scores["overall_score"],
                grade=eval_scores["grade"],
                verdict=eval_scores["verdict"],
                eval_data=await fgs_db.get_evaluation(eval_id) or eval_scores,
                scenario_data=current_scenario or {},
                run_data=run_data or {},
            )
        finally:
            if injection_attempted and not defer_rollback:
                status.stage = "rolling_back"
                status.message = "Rolling back the injected fault..."
                self._update_status(status)
                # Recovery must use the same lab identity as injection.  Do not
                # fall back to a process-wide EVE-NG configuration here.
                with eveng_credential_context(eveng_credentials):
                    rollback_task = asyncio.create_task(injector.rollback(scenario))
                    try:
                        rollback_succeeded, rollback_transcript = await asyncio.shield(rollback_task)
                    except asyncio.CancelledError:
                        rollback_succeeded, rollback_transcript = await rollback_task
                        raise

        if result is None:
            raise RuntimeError("FGS execution ended without an evaluation result")
        result.rollback_succeeded = rollback_succeeded
        result.rollback_transcript = rollback_transcript
        status.stage = "done" if rollback_succeeded else "rollback_failed"
        status.message = (
            f"Campaign complete. Score: {result.overall_score * 100:.1f}% ({result.grade})"
            if rollback_succeeded
            else "Campaign evaluated, but automatic rollback could not be verified"
        )
        self._update_status(status)
        return result

    async def rollback_prepared_campaign(
        self,
        campaign_id: str,
        scenario_id: str,
        *,
        agent_service,
        authz: Any,
        model_key: Optional[str] = None,
        eveng_credentials: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Run an explicitly requested recovery rollback for one proposal."""
        fgs_db = await get_fgs_db()
        scenario_data = await fgs_db.get_scenario(scenario_id)
        if not scenario_data or scenario_data.get("campaign_id") != campaign_id:
            raise ValueError("Prepared FGS scenario was not found for this campaign")
        scenario = FaultScenario.from_dict(scenario_data)
        status = CampaignStatus(campaign_id=campaign_id, scenario_id=scenario_id)
        status.stage = "rolling_back"
        status.message = f"Running explicit recovery rollback on {scenario.device}..."
        self._update_status(status)
        injector = FaultInjectorAgent(
            agent_service=agent_service, authz=authz,
            campaign_id=campaign_id, model_key=model_key,
        )
        with eveng_credential_context(eveng_credentials):
            success, transcript = await injector.rollback(scenario)
        status.stage = "recovered" if success else "recovery_failed"
        status.message = (
            "Recovery rollback was verified"
            if success
            else "Recovery rollback could not be verified"
        )
        self._update_status(status)
        return {
            "campaign_id": campaign_id,
            "scenario_id": scenario_id,
            "rollback_succeeded": success,
            "rollback_transcript": transcript,
        }

    async def run_campaign(
        self,
        lab_path: str,
        auto_rollback: bool = True,
        image_path: Optional[str] = None,
        agent_service=None,      # workerxy AgentService instance
        session_id: Optional[str] = None,
        fault_hint: Optional[str] = None,
        additional_context: Optional[str] = None,
        authz: Any = None,
        model_key: Optional[str] = None,
    ) -> CampaignResult:
        campaign_id = str(uuid.uuid4())
        status = CampaignStatus(campaign_id=campaign_id)
        if authz is None:
            # Preserve the local Streamlit single-user entry point while still
            # using the same WorkerXY lab-agent boundary as the NOC flow.
            from rbac import get_admin_resource_set
            authz = get_admin_resource_set(username="streamlit")

        try:
            # ── Stage 1: Topology Analysis ────────────────────────────────
            status.stage = "analyzing"
            status.message = "Analyzing topology..."
            self._update_status(status)

            if image_path:
                graph = await self.topology_analyzer.analyze_from_image(image_path)
            else:
                graph = await self.topology_analyzer.analyze_from_eveng(lab_path)

            # ── Stage 2: Fault Generation ────────────────────────────────
            status.stage = "generating"
            status.message = "LLM generating fault intent..."
            self._update_status(status)

            scenario: FaultScenario = await self.fault_generator.generate(
                graph, 
                campaign_id, 
                fault_hint, 
                additional_context
            )
            scenario.lab_path = lab_path or image_path

            # ── Stage 3: Save initial scenario intent ────────────────────
            fgs_db = await get_fgs_db()
            scenario_id = await fgs_db.save_scenario(scenario.to_dict())
            status.scenario_id = scenario_id
            status.message = f"Fault intent generated: {scenario.fault_type} on {scenario.device}"
            self._update_status(status)

            # ── Stage 4: Fault Injection Agent ───────────────────────────
            status.stage = "injecting"
            status.message = f"Agent injecting fault on {scenario.device}..."
            self._update_status(status)

            self.fault_injector_agent = FaultInjectorAgent(
                agent_service=agent_service,
                authz=authz,
                campaign_id=campaign_id,
                model_key=model_key,
            )
            success, transcript, commands_used = await self.fault_injector_agent.execute(scenario)

            if not success:
                status.stage = "error"
                status.error = f"Injection failed: {transcript}"
                self._update_status(status)
                raise RuntimeError(status.error)
                
            scenario.injection_commands = commands_used
            
            # Update scenario in DB with the exact commands used
            await fgs_db.save_scenario(scenario.to_dict())

            # (before_state is stored via save_scenario's ground_truth; the injector captures it)
            status.message = "Fault injected successfully. Waiting for NOC agent..."
            self._update_status(status)

            # ── Stage 5: Human-in-the-loop gate ──────────────────────────
            if self.human_in_the_loop:
                status.stage = "waiting_human"
                status.message = (
                    f"⏸️ Fault injected: '{scenario.fault_type}' on {scenario.device}. "
                    "Review and click 'Trigger NOC Agent' to continue."
                )
                self._update_status(status)
                # Block until the UI sets the event
                # Poll the threading.Event in a non-blocking async loop so we
                # don't starve the event loop while waiting for the UI click.
                self.human_trigger_event.clear()
                while not self.human_trigger_event.is_set():
                    await asyncio.sleep(0.5)

            # ── Stage 6: Run NOC Agent ────────────────────────────────────
            status.stage = "running_agent"
            status.message = "NOC agent is investigating..."
            self._update_status(status)

            started_at = datetime.now(timezone.utc).isoformat()
            noc_output = ""
            noc_tool_trace = []
            noc_confidence = 0.0

            if agent_service:
                noc_session = session_id or str(uuid.uuid4())
                prompt = scenario.noc_task_prompt
                if additional_context:
                    prompt += f"\n\n[System note: Additional Context for your task: {additional_context}]"
                response = await agent_service.process_message(
                    message=prompt,
                    session_id=noc_session,
                )
                if isinstance(response, dict):
                    noc_output = response.get("content", "")
                    noc_tool_trace = response.get("tool_calls", [])
                    noc_confidence = response.get("confidence", 0.0)
                else:
                    noc_output = str(response)
                    noc_tool_trace = []
                    noc_confidence = 0.0
            else:
                noc_output = "[No agent_service provided — skipped for testing]"

            ended_at = datetime.now(timezone.utc).isoformat()

            run_id = await fgs_db.save_campaign_run({
                "campaign_id": campaign_id,
                "scenario_id": scenario_id,
                "session_id": session_id,
                "noc_task_input": scenario.noc_task_prompt,
                "noc_output": noc_output,
                "noc_tool_trace": noc_tool_trace,
                "noc_confidence": noc_confidence,
                "started_at": started_at,
                "ended_at": ended_at,
            })
            status.run_id = run_id

            # ── Stage 7: Evaluate ────────────────────────────────────────
            status.stage = "evaluating"
            status.message = "LLM Judge evaluating agent performance..."
            self._update_status(status)

            scenario_db = await fgs_db.get_scenario(scenario_id)
            logger.info("agent has created a network scenario, for to test the agent")
            logger.info("scenario_db: " + str(scenario_db))
            run_db = await fgs_db.get_campaign_run(run_id)
            logger.info("Agent has completed working on this scenario........")
            logger.info("run_db: " + str(run_db))
            eval_scores = await self.evaluator.evaluate(scenario_db, run_db, additional_context)
            logger.info("The evaluator has completed assessment .....")
            logger.info("eval_scores: " + str(eval_scores))
            eval_id = await fgs_db.save_evaluation({
                "run_id": run_id,
                "scenario_id": scenario_id,
                **eval_scores,
            })
            status.eval_id = eval_id
            status.overall_score = eval_scores["overall_score"]
            status.grade = eval_scores["grade"]
            status.verdict = eval_scores["verdict"]

            # ── Stage 8: Auto-rollback ────────────────────────────────────
            if auto_rollback and self.fault_injector_agent:
                status.message = "Rolling back fault..."
                self._update_status(status)
                await self.fault_injector_agent.rollback(scenario)

            status.stage = "done"
            status.message = f"Campaign complete. Score: {eval_scores['overall_score']*100:.1f}% ({eval_scores['grade']})"
            self._update_status(status)

            eval_db = await fgs_db.get_evaluation(eval_id)

            return CampaignResult(
                campaign_id=campaign_id,
                scenario_id=scenario_id,
                run_id=run_id,
                eval_id=eval_id,
                overall_score=eval_scores["overall_score"],
                grade=eval_scores["grade"],
                verdict=eval_scores["verdict"],
                eval_data=eval_db or eval_scores,
                scenario_data=scenario_db or {},
                run_data=run_db or {},
            )

        except Exception as e:
            status.stage = "error"
            status.error = str(e)
            status.message = f"Campaign failed: {e}"
            self._update_status(status)
            logger.exception(f"Campaign {campaign_id} failed")
            raise
