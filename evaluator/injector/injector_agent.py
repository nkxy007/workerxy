"""FGS adapter for the authorized WorkerXY net_lab_agent execution boundary."""

import logging
from typing import Any, List, Tuple

from evaluator.generator.scenario_builder import FaultScenario

logger = logging.getLogger(__name__)


class FaultInjectorAgent:
    """Delegate approved FGS actions to WorkerXY's lab subagent.

    This class intentionally has no EVE-NG client or locally bound command tool.
    Keeping that transport inside ``net_lab_agent`` ensures FGS uses the same
    MCP discovery, RBAC, telemetry, and operational preflight as WorkerXY.
    """

    def __init__(
        self,
        *,
        agent_service: Any,
        authz: Any,
        campaign_id: str,
        model_key: str | None = None,
    ) -> None:
        self.agent_service = agent_service
        self.authz = authz
        self.campaign_id = campaign_id
        self.model_key = model_key

    async def _run(self, scenario: FaultScenario, action: str) -> dict[str, Any]:
        result = await self.agent_service.fgs_run_lab_agent(
            campaign_id=self.campaign_id,
            scenario=scenario,
            authz=self.authz,
            action=action,
            model_key=self.model_key,
        )
        if not isinstance(result, dict):
            raise RuntimeError("WorkerXY net_lab_agent returned an invalid FGS result")
        return result

    async def execute(self, scenario: FaultScenario) -> Tuple[bool, str, List[str]]:
        """Inject only through the authorized WorkerXY ``net_lab_agent``."""
        logger.info("FGS requesting net_lab_agent injection campaign=%s device=%s", self.campaign_id, scenario.device)
        try:
            result = await self._run(scenario, "inject")
            transcript = str(result.get("transcript") or result.get("error") or "No lab-agent transcript returned")
            return bool(result.get("success")), transcript, list(result.get("commands") or [])
        except Exception as exc:
            logger.error("FGS net_lab_agent injection failed: %s", exc, exc_info=True)
            return False, str(exc), []

    async def rollback(self, scenario: FaultScenario) -> Tuple[bool, str]:
        """Rollback only through the authorized WorkerXY ``net_lab_agent``."""
        logger.info("FGS requesting net_lab_agent rollback campaign=%s device=%s", self.campaign_id, scenario.device)
        try:
            result = await self._run(scenario, "rollback")
            transcript = str(result.get("transcript") or result.get("error") or "No lab-agent transcript returned")
            return bool(result.get("success")), transcript
        except Exception as exc:
            logger.error("FGS net_lab_agent rollback failed: %s", exc, exc_info=True)
            return False, str(exc)
