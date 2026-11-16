import logging
import json
import uuid
from datetime import datetime, timezone
from typing import Optional
from utils.routing_policy import RoutingDecision
from langchain_core.outputs import ChatResult
from net_deepagent_cli.communication.logger import setup_logger

logger = setup_logger("workerxy.router")

class RoutingTelemetry:
    """
    Handles logging of all routing decisions and execution outcomes.
    Optionally persists decisions to RoutingHistory (SQLite) for the feedback loop.
    """
    def __init__(self, history_enabled: bool = False):
        self._history_enabled = history_enabled
        self._history = None
        if history_enabled:
            try:
                from utils.routing_history import RoutingHistory
                self._history = RoutingHistory.get_instance()
            except Exception as e:
                logger.warning(f"[ROUTER] Could not initialize RoutingHistory: {e}")

    def log(
        self,
        decision: RoutingDecision,
        result: ChatResult,
        escalated: bool = False,
        agent_name: str = "unknown",
        detected_domain: str = "general",
        escalation_from: Optional[str] = None,
        quality_score: Optional[float] = None,
        routing_bias: Optional[str] = None,
    ):
        request_id = str(uuid.uuid4())
        ts = datetime.now(timezone.utc).isoformat()
        
        log_data = {
            "event_type": "routing_decision",
            "request_id": request_id,
            "timestamp": ts,
            "selected_model": decision.model_name,
            "selected_tier": decision.tier,
            "selection_reason": decision.reason,
            "estimated_cost_usd": decision.estimated_cost_usd,
            "escalated": escalated,
        }
        analyzer = decision.routing_metadata.get("analyzer") if isinstance(decision.routing_metadata, dict) else None
        if isinstance(analyzer, dict):
            # The Decisions analyzer deliberately exposes only bounded metadata;
            # raw operator input and raw provider responses never enter telemetry.
            log_data["analyzer"] = analyzer
        
        if result and result.generations and len(result.generations) > 0:
            message = result.generations[0].message
            if hasattr(message, "response_metadata") and "token_usage" in message.response_metadata:
                token_usage = message.response_metadata["token_usage"]
                log_data["actual_input_tokens"] = token_usage.get("prompt_tokens", 0)
                log_data["actual_output_tokens"] = token_usage.get("completion_tokens", 0)
                
        logger.info(f"[ROUTER] Decision Log: {json.dumps(log_data)}")

        # Persist to SQLite history for feedback loop
        if self._history:
            try:
                self._history.record(
                    request_id=request_id,
                    agent_name=agent_name,
                    detected_domain=detected_domain,
                    selected_model=decision.model_name,
                    selected_tier=decision.tier,
                    escalated=escalated,
                    escalation_from=escalation_from,
                    quality_score=quality_score,
                    routing_bias=routing_bias,
                    cost_usd=decision.estimated_cost_usd,
                )
            except Exception as e:
                logger.warning(f"[ROUTER] Failed to persist to history: {e}")
        
    def log_escalation(self, from_tier: str, to_tier: str, reason: str):
        logger.warning(f"[ROUTER] ⚡ Escalating request from {from_tier} to {to_tier}. Reason: {reason}")
