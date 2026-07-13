import logging
import json
import uuid
from datetime import datetime, timezone
from utils.routing_policy import RoutingDecision
from langchain_core.outputs import ChatResult
from net_deepagent_cli.communication.logger import setup_logger

logger = setup_logger("workerxy.router")

class RoutingTelemetry:
    """
    Handles logging of all routing decisions and execution outcomes.
    """
    def log(self, decision: RoutingDecision, result: ChatResult, escalated: bool = False):
        request_id = str(uuid.uuid4())
        
        # Detailed logging for traceability as requested
        log_data = {
            "event_type": "routing_decision",
            "request_id": request_id,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "selected_model": decision.model_name,
            "selected_tier": decision.tier,
            "selection_reason": decision.reason,
            "estimated_cost_usd": decision.estimated_cost_usd,
            "escalated": escalated,
        }
        
        if result and result.generations and len(result.generations) > 0:
            message = result.generations[0].message
            if hasattr(message, "response_metadata") and "token_usage" in message.response_metadata:
                token_usage = message.response_metadata["token_usage"]
                log_data["actual_input_tokens"] = token_usage.get("prompt_tokens", 0)
                log_data["actual_output_tokens"] = token_usage.get("completion_tokens", 0)
                
        logger.info(f"[ROUTER] Decision Log: {json.dumps(log_data)}")
        
    def log_escalation(self, from_tier: str, to_tier: str, reason: str):
        logger.warning(f"[ROUTER] ⚡ Escalating request from {from_tier} to {to_tier}. Reason: {reason}")
