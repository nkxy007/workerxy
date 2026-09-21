from dataclasses import dataclass, field
from typing import Optional, Callable
from utils.model_registry import ModelRegistry, ModelEntry, ModelCapabilities
from utils.request_analyzer import CapabilityRequirement
from net_deepagent_cli.communication.logger import setup_logger

logger = setup_logger("workerxy.router")

@dataclass
class RoutingDecision:
    model_name: str             # registry key
    tier: str                   # fast | medium | heavy
    reason: str                 # human-readable
    confidence: float           # 0.0-1.0
    estimated_cost_usd: float = 0.0
    escalation_allowed: bool = True
    routing_metadata: dict = field(default_factory=dict)
    _llm_getter: Optional[Callable] = field(default=None, repr=False)

    def get_llm(self):
        if self._llm_getter:
            return self._llm_getter()
        raise RuntimeError("No LLM getter attached to routing decision")


class RoutingPolicyEngine:
    """
    Selects the most cost-effective model that meets capability requirements.
    Optionally applies a history-based penalty to models that frequently escalate
    on a given domain (requires history_enabled=True).
    """
    TIER_ORDER = ["fast", "medium", "heavy"]

    def __init__(self, history_enabled: bool = False):
        self._history_enabled = history_enabled
        self._history = None
        if history_enabled:
            try:
                from utils.routing_history import RoutingHistory
                self._history = RoutingHistory.get_instance()
            except Exception as e:
                logger.warning(f"[ROUTER] Could not load RoutingHistory for feedback: {e}")

    def select(
        self,
        requirements: CapabilityRequirement,
        registry: ModelRegistry,
        agent_context: dict,
        budget_override: Optional[str] = None,
    ) -> RoutingDecision:

        candidates = (
            registry.get_models_by_tier(budget_override)
            if budget_override
            else registry.get_all_models()
        )

        # Enforce min_tier from agent_context
        min_tier = agent_context.get("min_tier")
        if min_tier and min_tier in self.TIER_ORDER:
            min_idx = self.TIER_ORDER.index(min_tier)
            candidates = [
                m for m in candidates
                if self.TIER_ORDER.index(m.tier) >= min_idx
            ]

        # Filter by context window capacity
        candidates = [
            m for m in candidates
            if m.context_window_tokens >= requirements.estimated_context_tokens * 1.2
        ]

        # Apply Routing Biases to weights
        weight_cap = 0.5
        weight_cost = 0.3
        weight_lat = 0.2
        
        bias = agent_context.get("routing_bias")
        if bias == "cost":
            weight_cost = 0.7; weight_cap = 0.2; weight_lat = 0.1
        elif bias == "fast":
            weight_lat = 0.7; weight_cost = 0.1; weight_cap = 0.2
        elif bias == "intelligence":
            weight_cap = 0.8; weight_cost = 0.1; weight_lat = 0.1
            
        scored = []
        for model in candidates:
            if requirements.accuracy_criticality >= 8:
                if model.capabilities.reasoning < requirements.reasoning_score:
                    continue
                if requirements.coding_score > 0 and model.capabilities.coding < requirements.coding_score:
                    continue
                if model.capabilities.domain_knowledge < requirements.domain_knowledge:
                    continue

            cap_score = self._capability_score(model.capabilities, requirements)
            if cap_score >= self._minimum_required_score(requirements):
                cost_score = 1.0 / (model.cost.input_per_1m_tokens + 0.01)
                latency_score = {"fast": 1.0, "medium": 0.5, "heavy": 0.2}.get(model.tier, 0.3)
                penalty = self._history_penalty(model.name, requirements.detected_domain)
                total = (cap_score * weight_cap) + (cost_score * weight_cost) + (latency_score * weight_lat) - penalty
                scored.append((total, model))

        if not scored:
            # No model meets requirements — escalate to heaviest
            heavy = registry.get_models_by_tier("heavy")
            fallback = heavy[0] if heavy else None
            return RoutingDecision(
                model_name=fallback.name if fallback else "unknown",
                tier="heavy",
                reason="No model met minimum requirements; using heaviest available",
                confidence=0.5,
                _llm_getter=fallback.get_llm if fallback else None,
            )

        scored.sort(key=lambda x: x[0], reverse=True)
        selected = scored[0][1]

        return RoutingDecision(
            model_name=selected.name,
            tier=selected.tier,
            reason=f"Selected {selected.tier} tier: cap_score={scored[0][0]:.2f}, "
                   f"reasoning req={requirements.reasoning_score} vs cap={selected.capabilities.reasoning}",
            confidence=0.85,
            estimated_cost_usd=self._estimate_cost(selected, requirements),
            _llm_getter=selected.get_llm,
        )

    def _capability_score(self, caps: ModelCapabilities, req: CapabilityRequirement) -> float:
        checks = [
            min(1.0, caps.reasoning / max(1, req.reasoning_score)),
            min(1.0, caps.coding / max(1, req.coding_score)) if req.coding_score > 0 else 1.0,
            min(1.0, caps.domain_knowledge / max(1, req.domain_knowledge)),
            min(1.0, caps.tool_use / 5) if req.tool_use_required else 1.0,
            min(1.0, caps.multi_step / 5) if req.multi_step else 1.0,
        ]
        return sum(checks) / len(checks)

    def _minimum_required_score(self, req: CapabilityRequirement) -> float:
        return 0.6 + (req.accuracy_criticality / 10) * 0.3

    def _history_penalty(self, model_name: str, domain: str) -> float:
        """Return a score penalty based on historical escalation rate for (model, domain).
        Returns 0.0 if history is disabled or there are fewer than 5 samples."""
        if not self._history:
            return 0.0
        rate = self._history.get_escalation_rate(model_name, domain)
        if rate is None:
            return 0.0
        if rate > 0.80:
            logger.debug(f"[ROUTER] History penalty -0.30 on {model_name} (domain={domain}, esc_rate={rate:.0%})")
            return 0.30
        if rate > 0.50:
            logger.debug(f"[ROUTER] History penalty -0.15 on {model_name} (domain={domain}, esc_rate={rate:.0%})")
            return 0.15
        return 0.0

    def _estimate_cost(self, model: ModelEntry, req: CapabilityRequirement) -> float:
        output_tokens = 500
        return (
            req.estimated_context_tokens / 1_000_000 * model.cost.input_per_1m_tokens +
            output_tokens / 1_000_000 * model.cost.output_per_1m_tokens
        )
