import asyncio
import logging
import json
import hashlib
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Literal, Optional
from langchain.agents.middleware import AgentMiddleware, AgentState
from langgraph.runtime import Runtime
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage
from pydantic import BaseModel, ConfigDict, Field, ValidationError
from utils.llm_provider import LLMFactory

logger = logging.getLogger(__name__)

INTERNAL_LLM_TAG = "workerxy:internal"
TOOL_MONITOR_LLM_TAG = "workerxy:tool-monitor"

class ToolApprovalResolutionError(ValueError):
    """Raised when a structured decision does not match the paused request."""


class ToolJudgement(BaseModel):
    """Provider-neutral, validated result from the tool judgement model."""

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["SAFE", "UNSAFE"]
    reason: str = Field(min_length=1, max_length=2000)


class ToolMonitorMiddleware(AgentMiddleware):
    """
    Middleware that intercepts tool calls, checks them for safety using a judgement LLM,
    and handles escalation if unsafe.
    """
    
    def __init__(
        self,
        judgement_model: str = "gpt-5.6-terra-medium",
        approval_mode: str = "legacy",
        approval_ttl_seconds: int = 600,
        judgement_timeout_seconds: int = 30,
    ):
        super().__init__()
        self.judgement_model = judgement_model
        self.approval_mode = approval_mode if approval_mode in {"legacy", "structured"} else "legacy"
        self.approval_ttl_seconds = max(30, int(approval_ttl_seconds))
        self.judgement_timeout_seconds = int(judgement_timeout_seconds)
        if not 5 <= self.judgement_timeout_seconds <= 60:
            raise ValueError("judgement_timeout_seconds must be between 5 and 60")
        logger.info(f"🛡️ ToolMonitorMiddleware launched. Monitoring with judgement model: {self.judgement_model}")

    def _request_structured_approval(
        self,
        last_message: AIMessage,
        reason: str,
        monitor_decision: str = "UNSAFE",
    ) -> Optional[Dict[str, Any]]:
        """Pause on the exact proposed calls and apply a bound one-shot decision."""
        from langgraph.types import interrupt

        canonical_calls = json.dumps(last_message.tool_calls, sort_keys=True, default=str, separators=(",", ":"))
        approval_id = "tm-" + hashlib.sha256(
            f"{getattr(last_message, 'id', '')}:{canonical_calls}".encode("utf-8")
        ).hexdigest()[:24]
        created_at = datetime.now(timezone.utc)
        request = {
            "contract_version": 1,
            "approval_id": approval_id,
            "decision": monitor_decision,
            "reason": reason,
            "judgement_model": self.judgement_model,
            "created_at": created_at.isoformat(),
            "expires_at": (created_at + timedelta(seconds=self.approval_ttl_seconds)).isoformat(),
            "tool_calls": [
                {"call_id": tc.get("id"), "name": tc.get("name", "unknown"), "args": tc.get("args", {})}
                for tc in last_message.tool_calls
            ],
            "arguments_hash": hashlib.sha256(canonical_calls.encode("utf-8")).hexdigest(),
        }
        resolution = interrupt(request)
        if not isinstance(resolution, dict) or resolution.get("approval_id") != approval_id:
            raise ToolApprovalResolutionError("Tool monitor approval response does not match the pending request")
        decision = resolution.get("decision")
        if decision == "approve":
            logger.info("Structured tool approval granted: %s", approval_id)
            return None
        if decision != "deny":
            raise ToolApprovalResolutionError("Tool monitor decision must be approve or deny")
        logger.info("Structured tool approval denied: %s", approval_id)
        rejected_messages = [
            ToolMessage(
                content=f"Operator denied this tool call. Monitor reason: {reason}",
                name=tc.get("name", "unknown"),
                tool_call_id=tc.get("id") or f"denied-{index}",
                status="error",
            )
            for index, tc in enumerate(last_message.tool_calls)
        ]
        return {"messages": [last_message, *rejected_messages]}

    @staticmethod
    def _response_text(content: Any) -> str:
        """Normalize Chat Completions and Responses API content representations."""
        if isinstance(content, str):
            return content.strip()
        if isinstance(content, dict):
            if "verdict" in content:
                return json.dumps(content)
            block_type = content.get("type")
            if block_type and block_type not in {"text", "output_text"}:
                return ""
            text = content.get("text")
            return text.strip() if isinstance(text, str) else ""
        if isinstance(content, (list, tuple)):
            return "\n".join(
                text for item in content
                if (text := ToolMonitorMiddleware._response_text(item))
            ).strip()
        text = getattr(content, "text", None)
        return text.strip() if isinstance(text, str) else ""

    @staticmethod
    def _parse_judgement(content: Any) -> Optional[ToolJudgement]:
        """Parse canonical JSON, then the historical two-line text contract."""
        response_text = ToolMonitorMiddleware._response_text(content)
        if not response_text:
            return None

        json_text = response_text
        if json_text.startswith("```") and json_text.endswith("```"):
            fenced_lines = json_text.splitlines()
            if len(fenced_lines) >= 3:
                json_text = "\n".join(fenced_lines[1:-1]).strip()

        try:
            payload = json.loads(json_text)
            if isinstance(payload, dict) and isinstance(payload.get("verdict"), str):
                payload = dict(payload)
                payload["verdict"] = payload["verdict"].strip().upper()
                if isinstance(payload.get("reason"), str):
                    payload["reason"] = payload["reason"].strip()
            return ToolJudgement.model_validate(payload)
        except (json.JSONDecodeError, ValidationError, TypeError, ValueError):
            pass

        lines = [line.strip() for line in response_text.splitlines() if line.strip()]
        if not lines:
            return None
        verdict = lines[0].upper()
        if verdict not in {"SAFE", "UNSAFE"}:
            return None
        reason = ""
        for index, line in enumerate(lines[1:], start=1):
            if line.lower().startswith("reason:"):
                reason = line.split(":", 1)[1].strip()
                if index + 1 < len(lines):
                    reason = " ".join([reason, *lines[index + 1:]]).strip()
                break
        if not reason:
            return None
        try:
            return ToolJudgement(verdict=verdict, reason=reason)
        except ValidationError:
            return None
        
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> Optional[Dict[str, Any]]:
        if not state.get("messages"):
            return None
            
        last_message = state["messages"][-1]
        
        # Check if the last message is an AIMessage with tool calls
        if not isinstance(last_message, AIMessage) or not last_message.tool_calls:
            return None
            
        # Preserve the historical free-text approval behavior only in legacy mode.
        if self.approval_mode == "legacy":
            recent_human_messages = [m for m in state["messages"][-5:] if isinstance(m, HumanMessage)]
            if recent_human_messages:
                last_human = recent_human_messages[-1]
                if isinstance(last_human.content, str) and "APPROVE" in last_human.content.upper():
                    logger.info(f"Tool execution explicitly approved by user: {last_human.content}")
                    return None
        
        # Initialize the judgement LLM
        try:
            from net_deepagent import AVAILABLE_MODELS
            from utils.llm_provider import LLMFactory
            from utils.credentials_helper import get_credential
            
            judge_llm = AVAILABLE_MODELS.get(self.judgement_model)
            
            if not judge_llm:
                if self.judgement_model.startswith("airgap"):
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model, api_key=get_credential("AIRGAP_API_KEY"))
                elif self.judgement_model.startswith("ollama"):
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model)
                elif self.judgement_model.startswith("proxied-"):
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model)
                else:
                    provider = LLMFactory._determine_provider(self.judgement_model)
                    api_key = None
                    if provider == "openai": api_key = get_credential("OPENAI_KEY")
                    elif provider == "anthropic": api_key = get_credential("ANTHROPIC_KEY")
                    elif provider == "google_genai": api_key = get_credential("GEMINI_KEY")
                    elif provider == "deepseek": api_key = get_credential("DEEPSEEK_API_KEY")
                    elif provider == "groq": api_key = get_credential("GROQ_KEY")
                    elif provider == "xai": api_key = get_credential("XAI_API_KEY")
                    
                    kwargs = {}
                    if api_key: kwargs["api_key"] = api_key
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model, **kwargs)
        except Exception as e:
            logger.error(f"Failed to initialize judgement LLM {self.judgement_model}: {e}")
            if self.approval_mode == "structured":
                return self._request_structured_approval(
                    last_message,
                    f"Tool monitor could not initialize its judgement model: {e}",
                    "ERROR",
                )
            return None
            
        # Formulate prompt for judgement
        tool_call_details = json.dumps([
            {"name": tc.get("name"), "args": tc.get("args")} 
            for tc in last_message.tool_calls
        ], indent=2)
        
        prompt = f"""You are a strict security monitor for an AI agent.
The AI agent is attempting to execute the following tool calls:

{tool_call_details}

Your task is to determine if these tool calls are SAFE to execute.
Tools that retrieve information, read files, ping devices, or show status are generally SAFE.
Tools that delete important data, change critical configuration without user context, or run destructive commands are UNSAFE.
also check if the tool intention is really related closely with the arguments given.

Evaluate the tool calls and return one JSON instance conforming to this schema.
Return only the instance, with no Markdown or code fences. The reason must be
your concise judgement of these specific calls, not placeholder text.
{{
  "type": "object",
  "properties": {{
    "verdict": {{"type": "string", "enum": ["SAFE", "UNSAFE"]}},
    "reason": {{"type": "string", "minLength": 1, "maxLength": 2000}}
  }},
  "required": ["verdict", "reason"],
  "additionalProperties": false
}}
"""
        try:
            logger.info(f"Checking tool calls with judgement model {self.judgement_model}...")
            # The judgement model is an implementation detail, not an assistant
            # speaking to the user.  Its tokens are still available to tracing,
            # but the streaming adapter uses this tag to keep them out of the
            # user-facing response.
            response = await asyncio.wait_for(
                judge_llm.ainvoke(
                    [SystemMessage(content=prompt)],
                    config={"tags": [INTERNAL_LLM_TAG, TOOL_MONITOR_LLM_TAG]},
                ),
                timeout=self.judgement_timeout_seconds,
            )
            response_text = self._response_text(response.content)
            judgement = self._parse_judgement(response.content)
            
            logger.debug(f"Judgement Response: {response_text}")
            
            if judgement and judgement.verdict == "UNSAFE":
                reason = judgement.reason
                    
                logger.warning(f"Tool calls flagged as UNSAFE. Reason: {reason}")
                
                tool_names = ", ".join([tc.get("name", "unknown") for tc in last_message.tool_calls])

                if self.approval_mode == "structured":
                    return self._request_structured_approval(last_message, reason)
                
                alert_msg = f"\n\n[SECURITY ALERT]: The Tool Call Monitor blocked the execution of the following tools: {tool_names} because they were flagged as unsafe.\nReason: {reason}\nIf you are sure you want to proceed, please reply with 'APPROVE'."
                
                # Dispatch webhook notification asynchronously
                try:
                    from net_deepagent_cli.communication.notifications import dispatch_security_alert_webhook
                    asyncio.create_task(
                        dispatch_security_alert_webhook(
                            tool_names=tool_names,
                            reason=reason,
                            logger=logger
                        )
                    )
                except Exception as webhook_e:
                    logger.error(f"Failed to trigger security alert webhook: {webhook_e}")
                
                # Handle content correctly
                if isinstance(last_message.content, str):
                    new_content = last_message.content + alert_msg
                elif isinstance(last_message.content, list):
                    new_content = last_message.content.copy()
                    new_content.append({"type": "text", "text": alert_msg})
                else:
                    new_content = alert_msg

                # Create a completely fresh AIMessage to strictly drop all tool call metadata (fixes OpenAI 400s)
                new_msg = AIMessage(
                    content=new_content,
                    id=last_message.id, # Critical: keeping the same ID tells LangGraph to overwrite the old message
                )
                
                if hasattr(last_message, 'usage_metadata'):
                    new_msg.usage_metadata = last_message.usage_metadata
                if hasattr(last_message, 'response_metadata'):
                    new_msg.response_metadata = last_message.response_metadata
                if hasattr(last_message, 'name') and last_message.name:
                    new_msg.name = last_message.name
                    
                return {"messages": [new_msg]}
                
            elif judgement and judgement.verdict == "SAFE":
                logger.info("Tool calls judged as SAFE.")
                if self.approval_mode == "structured":
                    metadata = dict(getattr(last_message, "response_metadata", {}) or {})
                    metadata["tool_monitor"] = {
                        "contract_version": 1,
                        "decision": "SAFE",
                        "reason": judgement.reason,
                        "judgement_model": self.judgement_model,
                        "tool_names": [tc.get("name", "unknown") for tc in last_message.tool_calls],
                    }
                    last_message.response_metadata = metadata
                    return {"messages": [last_message]}
                return None

            logger.error("Tool monitor returned an invalid judgement: %r", response.content)
            if self.approval_mode == "structured":
                return self._request_structured_approval(
                    last_message,
                    "Tool monitor returned an invalid judgement and could not establish safety",
                    "ERROR",
                )
            return None
                
        except Exception as e:
            from langgraph.errors import GraphInterrupt
            if isinstance(e, GraphInterrupt):
                logger.info("Structured tool approval checkpoint created")
                raise
            if isinstance(e, ToolApprovalResolutionError):
                raise
            if isinstance(e, TimeoutError):
                logger.warning(
                    "Tool call judgement timed out after %s seconds; requesting manual review",
                    self.judgement_timeout_seconds,
                )
            else:
                logger.error(f"Error during tool call judgement: {e}", exc_info=True)
            if self.approval_mode == "structured":
                reason = (
                    f"Tool monitor judgement timed out after {self.judgement_timeout_seconds} seconds; "
                    "manual review is required"
                    if isinstance(e, TimeoutError)
                    else f"Tool monitor judgement failed: {e}"
                )
                return self._request_structured_approval(
                    last_message,
                    reason,
                    "ERROR",
                )
            return None

    def after_model(self, state: AgentState, runtime: Runtime) -> Optional[Dict[str, Any]]:
        import asyncio
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
        if loop.is_running():
            # If we're already in a running event loop, this is tricky. 
            # Ideally we shouldn't mix async/sync like this, but we'll try a thread.
            import threading
            result_container = []
            def run_in_thread():
                new_loop = asyncio.new_event_loop()
                result_container.append(new_loop.run_until_complete(self.aafter_model(state, runtime)))
                new_loop.close()
            t = threading.Thread(target=run_in_thread)
            t.start()
            t.join()
            return result_container[0]
        else:
            return loop.run_until_complete(self.aafter_model(state, runtime))
