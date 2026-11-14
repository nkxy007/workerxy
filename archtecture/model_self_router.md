# WorkerXY Dynamic Model Routing System

## Architecture Document

**Project:** WorkerXY AI Agentic Platform
**Component:** Dynamic LLM Model Router
**Status:** Architecture — Approved for Branch Implementation
**Version:** 2.0
**Last Updated:** July 2026

---

## Development & Branching Strategy

> **IMPORTANT:** This feature must be built and validated in isolation before merging into `main`.

The implementation will follow this branching strategy:

```
main
 |
 └──> feature/dynamic-model-router
          |
          ├──> feature/dynamic-model-router/phase1-registry
          ├──> feature/dynamic-model-router/phase2-analyzer
          ├──> feature/dynamic-model-router/phase3-escalation
          └──> feature/dynamic-model-router/phase4-feedback
```

**Workflow:**

1. Branch from `main` → `feature/dynamic-model-router`
2. Each phase is a sub-branch merged via PR into `feature/dynamic-model-router`
3. The `--router-enabled` CLI flag (see Section 6.2) gates all routing logic; without it the agent behaves exactly as today
4. Phase 1 must pass all existing tests + new router unit tests before Phase 2 begins
5. Final merge to `main` only after all phases pass integration tests with real agents

---

# 1. Objective

Currently WorkerXY allows users to statically select the LLM model used by the main agent and subagents. The model is fixed at agent startup time and does not change regardless of the nature or complexity of incoming tasks.

**Current architecture:**

```
User
 |
 v
WorkerXY Agent (net_deepagent.py)
 |
 +──> User-selected LLM (static, set once at init)
 |
 +──> SubAgents (subagents/)
        |
        +──> Same user-selected LLM (also static)
```

**Objective:** Introduce an intelligent model routing layer that dynamically selects the best model for each request, per-turn, without user intervention.

The goal is **not** to always select the most powerful model.

The goal is:

> **Select the cheapest model that can reliably complete the task at hand.**

The router optimises for:

- Response quality / accuracy
- Cost per token
- Latency / response time
- Reasoning capability required
- Context window requirements
- Multi-provider reliability / fallback
- Historical success rate per request type

---

# 2. Scope

## In Scope (This Feature)

- Dynamic model selection for the WorkerXY main agent (main agent in `net_deepagent.py`)
- Dynamic model selection for all DeepAgent subagents (those in `subagents/`)
- Model capability registry (replaces the flat `AVAILABLE_MODELS` dict)
- Per-request complexity analysis
- Routing policy engine
- Confidence-based escalation (try cheap → escalate if confidence low)
- Routing telemetry (every decision logged)
- Feedback loop for performance-based optimisation

## Out of Scope (Future)

- Routing requests to different functional *subagents* (agent router)
- Dynamic skill selection
- Dynamic tool selection
- Autonomous agent creation / spawning
- Multi-agent coordination

---

# 3. Target Architecture

## 3.1 High-Level System View

```
                           User Request
                                |
                                v

                     +------------------+
                     | WorkerXY Agent   |
                     | (net_deepagent)  |
                     +------------------+
                                |
                                v
                     +------------------+
                     |  Model Router    |  <──  Model Registry
                     |  (per-turn)      |  <──  Request Analyzer
                     |                  |  <──  Routing Policy
                     +------------------+  <──  Telemetry Logger
                                |
             +──────────────────+──────────────────+
             |                  |                  |
             v                  v                  v
        Fast Model         Medium Model      Reasoning Model
     (low cost/latency)   (balanced)       (max capability)
         e.g.                  e.g.              e.g.
     gpt-5.6-terra-medium             gpt-5.4          gpt-5.6-sol-high
     gemini-3-flash       gpt-5.1-medium     grok-4.5-high
     gpt-5.4-nano         claude-4.6-sonnet  claude-5-fable-high
```

## 3.2 Router as Agent Middleware

The router **does not replace the agent**. It injects itself between the agent's turn loop and the LLM call.

```
Agent Turn Loop:
  ┌──────────────────────────────────────────────────┐
  │  1. Receive message / tool result                │
  │  2. [NEW] ModelRouter.select_for_turn(context)   │  ← injection point
  │  3. Call selected LLM                            │
  │  4. [NEW] Evaluator.assess(response)             │  ← optional post-call
  │  5. Route to tools / return answer               │
  └──────────────────────────────────────────────────┘
```

The agent **does not know** which model was selected. The router is a transparent abstraction.

## 3.3 Subagent Integration

Every subagent dict (inline and file-based in `subagents/`) currently has a `"model"` key that is set statically at `create_network_agent()` time. With the router enabled, the `"model"` key is set to a `RouterAwareLLM` wrapper that internally routes each call.

```python
# Current (static):
LAN_subagent = {
    "name": "LAN_subagent",
    "model": subagent_model,   # fixed
    ...
}

# New (dynamic):
LAN_subagent = {
    "name": "LAN_subagent",
    "model": RouterAwareLLM(
        router=model_router,
        agent_name="LAN_subagent",
        agent_context={"domain": "network", "tools": lan_tools}
    ),
    ...
}
```

---

# 4. Design Principles

## 4.1 Capability Matching (Not Intelligence Ranking)

The router does **not** rank models as "smarter" or "dumber". It matches **required capabilities** to **model capabilities**.

Every request produces a `CapabilityRequirement` object:

```python
@dataclass
class CapabilityRequirement:
    reasoning_score: int         # 0-10
    coding_score: int            # 0-10
    domain_knowledge: int        # 0-10
    estimated_context_tokens: int
    multi_step: bool             # multi-step planning required?
    tool_use_required: bool      # will need tool calls?
    output_format_strict: bool   # requires structured JSON / schema?
    ambiguity: int               # 0-10, how ambiguous is the request?
    accuracy_criticality: int    # 0-10, how bad is a wrong answer?
    detected_domain: str         # e.g. "network", "cloud", "general"
    analysis_confidence: float   # 0.0-1.0
    reasoning_notes: str         # human-readable explanation
```

## 4.2 Cheapest Sufficient Model

The policy engine selects the **cheapest model whose capability scores meet or exceed** all requirements. It never selects a more expensive model unless required.

## 4.3 Transparent to Agents

Agents, subagents, tools, and prompts require **zero changes** to work with the router. The router is a drop-in replacement for the LLM argument.

## 4.4 Graceful Degradation

If the router fails (registry unavailable, analyzer error, etc.), it **falls back to the statically configured model**. The router must never block request processing.

## 4.5 Observable

Every routing decision is logged with full context so routing quality can be measured and improved.

---

# 5. Core Components

## 5.1 Model Registry

The Model Registry is the source of truth for all available models and their capabilities. It replaces the flat `AVAILABLE_MODELS` dict in `net_deepagent.py`.

### 5.1.1 Registry Schema

> **NOTE — Real Data Required:** The capability scores, cost figures, context window sizes, and latency
> benchmarks in `model_registry.yaml` must be sourced from **official provider documentation and
> independent benchmarks** (e.g. MMLU, GPQA, HumanEval, HellaSwag, provider pricing pages).
> Placeholder / estimated values are **not acceptable** in the final file.
> Each entry must include a `data_source` comment citing where the numbers came from.
> The implementation plan will include a dedicated research task for this before Phase 1 begins.

```yaml
# config/model_registry.yaml
# IMPORTANT: All capability scores must be backed by cited benchmarks.
# Cost figures sourced from official provider pricing pages at time of registry creation.
# Add data_source comments to each model entry during implementation.

models:

  # ── Fast / Low Cost Tier ─────────────────────────────────────────────

  gpt-5.6-terra-medium:
    display_name: "GPT-5 Mini"
    provider: openai
    api_model_name: "gpt-5.6-terra-medium"
    tier: fast
    credential_key: OPENAI_KEY
    use_responses_api: false
    reasoning_effort: null

    capabilities:
      reasoning: 4
      coding: 5
      domain_knowledge: 5
      context_window: 6
      tool_use: 7
      structured_output: 8
      multi_step: 4

    context_window_tokens: 128000

    cost:
      input_per_1m_tokens: 0.40
      output_per_1m_tokens: 1.60

    latency:
      typical_ttft_ms: 300
      rating: excellent

    reliability:
      uptime_sla: 99.9
      fallback_model: gpt-5.4-nano

    tags: [fast, cheap, tool-use, action]

  gpt-5.4-nano:
    display_name: "GPT-5.4 Nano"
    provider: openai
    api_model_name: "gpt-5.4-nano"
    tier: fast
    credential_key: OPENAI_KEY
    use_responses_api: true

    capabilities:
      reasoning: 3
      coding: 4
      domain_knowledge: 4
      context_window: 5
      tool_use: 7
      structured_output: 9
      multi_step: 3

    context_window_tokens: 64000

    cost:
      input_per_1m_tokens: 0.15
      output_per_1m_tokens: 0.60

    latency:
      typical_ttft_ms: 200
      rating: excellent

    tags: [fast, ultra-cheap, structured-output, fallback]

  gemini-3-flash:
    display_name: "Gemini 3 Flash"
    provider: google_genai
    api_model_name: "gemini-3-flash-preview"
    tier: fast
    credential_key: GEMINI_KEY

    capabilities:
      reasoning: 5
      coding: 5
      domain_knowledge: 5
      context_window: 9
      tool_use: 6
      structured_output: 7
      multi_step: 5

    context_window_tokens: 1000000

    cost:
      input_per_1m_tokens: 0.075
      output_per_1m_tokens: 0.30

    latency:
      typical_ttft_ms: 400
      rating: good

    tags: [fast, long-context, cheap]

  # ── Medium / Balanced Tier ───────────────────────────────────────────

  gpt-5.1-medium:
    display_name: "GPT-5.1 (Medium Reasoning)"
    provider: openai
    api_model_name: "gpt-5.1"
    tier: medium
    credential_key: OPENAI_KEY
    use_responses_api: true
    reasoning_effort: medium

    capabilities:
      reasoning: 8
      coding: 8
      domain_knowledge: 8
      context_window: 7
      tool_use: 9
      structured_output: 9
      multi_step: 8

    context_window_tokens: 200000

    cost:
      input_per_1m_tokens: 2.00
      output_per_1m_tokens: 8.00

    latency:
      typical_ttft_ms: 1500
      rating: good

    tags: [medium, reasoning, balanced, network-ops]

  gpt-5.4:
    display_name: "GPT-5.4"
    provider: openai
    api_model_name: "gpt-5.4"
    tier: medium
    credential_key: OPENAI_KEY
    use_responses_api: true

    capabilities:
      reasoning: 7
      coding: 8
      domain_knowledge: 7
      context_window: 8
      tool_use: 9
      structured_output: 9
      multi_step: 7

    context_window_tokens: 256000

    cost:
      input_per_1m_tokens: 1.50
      output_per_1m_tokens: 6.00

    latency:
      typical_ttft_ms: 800
      rating: good

    tags: [medium, balanced, tool-use, coding]

  claude-4.6-sonnet:
    display_name: "Claude Sonnet 4.6"
    provider: anthropic
    api_model_name: "claude-sonnet-4.6"
    tier: medium
    credential_key: ANTHROPIC_KEY

    capabilities:
      reasoning: 8
      coding: 9
      domain_knowledge: 8
      context_window: 8
      tool_use: 8
      structured_output: 8
      multi_step: 8

    context_window_tokens: 200000

    cost:
      input_per_1m_tokens: 3.00
      output_per_1m_tokens: 15.00

    latency:
      typical_ttft_ms: 1000
      rating: good

    tags: [medium, coding, analysis, balanced]

  grok-4.5-medium:
    display_name: "Grok 4.5 (Medium)"
    provider: xai
    api_model_name: "grok-4.5"
    tier: medium
    credential_key: XAI_API_KEY
    reasoning_effort: medium

    capabilities:
      reasoning: 8
      coding: 8
      domain_knowledge: 8
      context_window: 8
      tool_use: 8
      structured_output: 7
      multi_step: 8

    context_window_tokens: 131072

    cost:
      input_per_1m_tokens: 3.00
      output_per_1m_tokens: 15.00

    latency:
      typical_ttft_ms: 1200
      rating: good

    tags: [medium, reasoning, analysis]

  # ── Heavy / Reasoning Tier ───────────────────────────────────────────

  gpt-5.6-sol-high:
    display_name: "GPT-5.6 Sol (High Reasoning)"
    provider: openai
    api_model_name: "gpt-5.6-sol"
    tier: heavy
    credential_key: OPENAI_KEY
    use_responses_api: true
    reasoning_effort: high

    capabilities:
      reasoning: 10
      coding: 10
      domain_knowledge: 10
      context_window: 9
      tool_use: 10
      structured_output: 10
      multi_step: 10

    context_window_tokens: 256000

    cost:
      input_per_1m_tokens: 15.00
      output_per_1m_tokens: 60.00

    latency:
      typical_ttft_ms: 5000
      rating: moderate

    tags: [heavy, max-reasoning, premium, complex-tasks]

  gpt-5.6-terra-high:
    display_name: "GPT-5.6 Terra (High Reasoning)"
    provider: openai
    api_model_name: "gpt-5.6-terra"
    tier: heavy
    credential_key: OPENAI_KEY
    use_responses_api: true
    reasoning_effort: high

    capabilities:
      reasoning: 10
      coding: 9
      domain_knowledge: 10
      context_window: 10
      tool_use: 9
      structured_output: 9
      multi_step: 10

    context_window_tokens: 512000

    cost:
      input_per_1m_tokens: 20.00
      output_per_1m_tokens: 80.00

    latency:
      typical_ttft_ms: 8000
      rating: slow

    tags: [heavy, ultra-long-context, premium]

  grok-4.5-high:
    display_name: "Grok 4.5 (High)"
    provider: xai
    api_model_name: "grok-4.5"
    tier: heavy
    credential_key: XAI_API_KEY
    reasoning_effort: high

    capabilities:
      reasoning: 10
      coding: 9
      domain_knowledge: 9
      context_window: 8
      tool_use: 8
      structured_output: 7
      multi_step: 10

    context_window_tokens: 131072

    cost:
      input_per_1m_tokens: 15.00
      output_per_1m_tokens: 75.00

    latency:
      typical_ttft_ms: 4000
      rating: moderate

    tags: [heavy, reasoning, premium]

  claude-5-fable-high:
    display_name: "Claude Fable 5 (High)"
    provider: anthropic
    api_model_name: "claude-fable-5"
    tier: heavy
    credential_key: ANTHROPIC_KEY
    reasoning_effort: high

    capabilities:
      reasoning: 10
      coding: 10
      domain_knowledge: 10
      context_window: 9
      tool_use: 9
      structured_output: 10
      multi_step: 10

    context_window_tokens: 200000

    cost:
      input_per_1m_tokens: 18.00
      output_per_1m_tokens: 90.00

    latency:
      typical_ttft_ms: 6000
      rating: slow

    tags: [heavy, premium, complex-reasoning]
```

### 5.1.2 Registry Implementation

```python
# utils/model_registry.py

from dataclasses import dataclass, field
from typing import Dict, List, Optional
from langchain_core.language_models.chat_models import BaseChatModel
import yaml, os

@dataclass
class ModelCapabilities:
    reasoning: int            # 0-10
    coding: int               # 0-10
    domain_knowledge: int     # 0-10
    context_window: int       # 0-10 (relative)
    tool_use: int             # 0-10
    structured_output: int    # 0-10
    multi_step: int           # 0-10

@dataclass
class ModelCost:
    input_per_1m_tokens: float
    output_per_1m_tokens: float

@dataclass
class ModelEntry:
    name: str
    display_name: str
    provider: str
    api_model_name: str
    tier: str                       # "fast" | "medium" | "heavy"
    credential_key: str
    capabilities: ModelCapabilities
    context_window_tokens: int
    cost: ModelCost
    tags: List[str] = field(default_factory=list)
    use_responses_api: bool = False
    reasoning_effort: Optional[str] = None
    fallback_model: Optional[str] = None
    _llm_instance: Optional[BaseChatModel] = field(default=None, repr=False)

    def get_llm(self) -> BaseChatModel:
        if self._llm_instance is None:
            self._llm_instance = self._build_llm()
        return self._llm_instance

    def _build_llm(self) -> BaseChatModel:
        from utils.llm_provider import LLMFactory
        from utils.credentials_helper import get_credential
        kwargs = {"api_key": get_credential(self.credential_key)}
        if self.use_responses_api:
            kwargs["use_responses_api"] = True
        if self.reasoning_effort:
            kwargs["reasoning"] = {"effort": self.reasoning_effort}
        return LLMFactory.get_llm(model_name=self.api_model_name, **kwargs)


class ModelRegistry:
    """
    Singleton registry of all available LLM models.
    Loads from config/model_registry.yaml but can be extended at runtime.
    """
    _instance: Optional["ModelRegistry"] = None

    def __init__(self, config_path: str = "config/model_registry.yaml"):
        self._models: Dict[str, ModelEntry] = {}
        if os.path.exists(config_path):
            self._load_from_yaml(config_path)

    @classmethod
    def get_instance(cls, config_path: str = "config/model_registry.yaml") -> "ModelRegistry":
        if cls._instance is None:
            cls._instance = cls(config_path)
        return cls._instance

    def get_model(self, name: str) -> Optional[ModelEntry]:
        return self._models.get(name)

    def get_all_models(self) -> List[ModelEntry]:
        return list(self._models.values())

    def get_models_by_tier(self, tier: str) -> List[ModelEntry]:
        return [m for m in self._models.values() if m.tier == tier]

    def get_models_by_tag(self, tag: str) -> List[ModelEntry]:
        return [m for m in self._models.values() if tag in m.tags]

    def register_model(self, entry: ModelEntry):
        self._models[entry.name] = entry

    def _load_from_yaml(self, path: str):
        with open(path) as f:
            data = yaml.safe_load(f)
        for name, m in data.get("models", {}).items():
            caps = ModelCapabilities(**m["capabilities"])
            cost = ModelCost(**m["cost"])
            entry = ModelEntry(
                name=name,
                display_name=m.get("display_name", name),
                provider=m["provider"],
                api_model_name=m["api_model_name"],
                tier=m["tier"],
                credential_key=m["credential_key"],
                capabilities=caps,
                context_window_tokens=m["context_window_tokens"],
                cost=cost,
                tags=m.get("tags", []),
                use_responses_api=m.get("use_responses_api", False),
                reasoning_effort=m.get("reasoning_effort"),
                fallback_model=m.get("fallback_model"),
            )
            self._models[name] = entry
```

---

## 5.2 Request Intelligence Analyzer

The Analyzer inspects the current message and conversation context to produce a `CapabilityRequirement`.

### 5.2.1 Analyzer Output Schema

```python
@dataclass
class CapabilityRequirement:
    reasoning_score: int         # 0-10
    coding_score: int            # 0-10
    domain_knowledge: int        # 0-10
    estimated_context_tokens: int
    multi_step: bool
    tool_use_required: bool
    output_format_strict: bool
    ambiguity: int               # 0-10
    accuracy_criticality: int    # 0-10
    detected_domain: str         # e.g. "network", "cloud", "general"
    analysis_confidence: float   # 0.0-1.0
    reasoning_notes: str         # human-readable explanation
```

### 5.2.2 Analyzer Implementation Strategy

**Phase 1 — Heuristic Analyzer (no extra LLM call)**

```python
class HeuristicAnalyzer:
    """
    Fast, zero-cost analyzer using keyword matching and message structure.
    No additional LLM call required.
    """
    HEAVY_KEYWORDS = [
        "analyse", "analyze", "debug", "troubleshoot", "why is",
        "root cause", "compare", "design", "architect", "plan",
        "multi-step", "workflow", "sequence", "ospf", "bgp",
        "incident", "outage", "complex"
    ]
    CODE_KEYWORDS = [
        "code", "script", "python", "ansible", "terraform",
        "write a", "implement", "function", "class", "config"
    ]
    TOOL_KEYWORDS = [
        "check", "ping", "run", "execute", "show", "fetch",
        "get", "retrieve", "connect", "ssh", "query"
    ]

    def analyze(self, message: str, context: dict) -> CapabilityRequirement:
        msg_lower = message.lower()
        word_count = len(message.split())

        reasoning = sum(2 for kw in self.HEAVY_KEYWORDS if kw in msg_lower)
        reasoning = min(10, max(1, reasoning))
        coding = sum(2 for kw in self.CODE_KEYWORDS if kw in msg_lower)
        coding = min(10, max(0, coding))
        tool_required = any(kw in msg_lower for kw in self.TOOL_KEYWORDS)
        estimated_tokens = word_count * 1.3 + context.get("history_tokens", 0)

        return CapabilityRequirement(
            reasoning_score=reasoning,
            coding_score=coding,
            domain_knowledge=6 if reasoning > 5 else 3,
            estimated_context_tokens=int(estimated_tokens),
            multi_step=reasoning > 6,
            tool_use_required=tool_required,
            output_format_strict=False,
            ambiguity=3,
            accuracy_criticality=5,
            detected_domain=self._detect_domain(msg_lower),
            analysis_confidence=0.7,
            reasoning_notes=f"Heuristic: reasoning={reasoning}, coding={coding}, tool={tool_required}"
        )

    def _detect_domain(self, msg_lower: str) -> str:
        if any(kw in msg_lower for kw in ["bgp", "ospf", "vlan", "switch", "router", "lan", "wan"]):
            return "network"
        if any(kw in msg_lower for kw in ["aws", "azure", "gcp", "cloud", "s3", "ec2"]):
            return "cloud"
        if any(kw in msg_lower for kw in ["python", "code", "script", "function", "class"]):
            return "coding"
        return "general"
```

**Phase 2 — LLM Classifier (uses cheapest fast model)**

```python
class LLMAnalyzer:
    """
    Uses a cheap fast model to classify request complexity.
    Output is structured JSON matching CapabilityRequirement.
    Falls back to HeuristicAnalyzer on failure.
    """
    SYSTEM_PROMPT = """You are a request complexity classifier.
Analyse the given request and return a JSON with these exact fields:
reasoning_score (int 0-10), coding_score (int 0-10),
domain_knowledge (int 0-10), multi_step (bool), tool_use_required (bool),
ambiguity (int 0-10), accuracy_criticality (int 0-10),
detected_domain (string: network|cloud|coding|general).
Respond only with valid JSON, no markdown."""

    def __init__(self, registry: ModelRegistry):
        fast_models = registry.get_models_by_tier("fast")
        self._llm = fast_models[0].get_llm().with_structured_output(CapabilityRequirement)
        self._fallback = HeuristicAnalyzer()

    def analyze(self, message: str, context: dict) -> CapabilityRequirement:
        try:
            result = self._llm.invoke([
                SystemMessage(content=self.SYSTEM_PROMPT),
                HumanMessage(content=message)
            ])
            return result
        except Exception:
            return self._fallback.analyze(message, context)
```

---

## 5.3 Routing Policy Engine

The Policy Engine applies selection rules to pick the cheapest sufficient model. It can be influenced by user-provided **Routing Biases**.

### 5.3.1 Routing Biases (User Preferences)

Users can steer the router's behavior via CLI flags that modify the scoring weights:

| CLI Flag | Intent | Scoring Impact |
|---|---|---|
| `--bias-cost` | "Just give me the absolute cheapest model that works" | Cost multiplier x3 |
| `--bias-fast` | "I need answers immediately, latency is paramount" | Latency multiplier x3 |
| `--bias-intelligence` | "I want the smartest possible answer, don't worry about cost" | Capability score multiplier x2, overrides min_tier to `medium` |
| `--bias-reliability` | "Prioritize models with high uptime SLAs" | Filters out preview/beta models, strict fallback requirements |

*If no bias is provided, the engine uses the default balanced formula: 50% capability, 30% cost, 20% latency.*

### 5.3.2 Selection Algorithm

```python
@dataclass
class RoutingDecision:
    model_name: str             # registry key
    tier: str                   # fast | medium | heavy
    reason: str                 # human-readable
    confidence: float           # 0.0-1.0
    estimated_cost_usd: float = 0.0
    escalation_allowed: bool = True
    routing_metadata: dict = field(default_factory=dict)
    _llm_getter: Optional[callable] = field(default=None, repr=False)

    def get_llm(self):
        if self._llm_getter:
            return self._llm_getter()
        raise RuntimeError("No LLM getter attached to routing decision")


class RoutingPolicyEngine:
    """
    Selects the most cost-effective model that meets capability requirements.
    """
    TIER_ORDER = ["fast", "medium", "heavy"]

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
            cap_score = self._capability_score(model.capabilities, requirements)
            if cap_score >= self._minimum_required_score(requirements):
                cost_score = 1.0 / (model.cost.input_per_1m_tokens + 0.01)
                latency_score = {"fast": 1.0, "medium": 0.5, "heavy": 0.2}.get(model.tier, 0.3)
                total = (cap_score * weight_cap) + (cost_score * weight_cost) + (latency_score * weight_lat)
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

    def _estimate_cost(self, model: ModelEntry, req: CapabilityRequirement) -> float:
        output_tokens = 500
        return (
            req.estimated_context_tokens / 1_000_000 * model.cost.input_per_1m_tokens +
            output_tokens / 1_000_000 * model.cost.output_per_1m_tokens
        )
```

---

## 5.4 Confidence & Escalation Manager

After the initial response is generated, an optional evaluator assesses quality and triggers escalation to a higher-tier model if needed.

### 5.4.1 Escalation Flow

```
Incoming Request
      |
      v
[Analyzer] → CapabilityRequirement
      |
      v
[Policy Engine] → RoutingDecision (cheapest sufficient)
      |
      v
[LLM Call — tier selected]
      |
      v
[ConfidenceEvaluator]
      |
      ├──> quality_score >= 0.7? ──> Return response
      |
      └──> quality_score < 0.7?
                |
                v
           [Escalate to next tier]
                |
                v
           [LLM Call — next tier]
                |
                v
           [ConfidenceEvaluator]
                |
                ├──> quality_score >= 0.7? ──> Return response
                |
                └──> Still low? ──> Max escalations → Return best attempt
```

### 5.4.2 Escalation Thresholds

| Scenario | Threshold | Action |
|---|---|---|
| Fast model low confidence | < 0.60 | Escalate to medium |
| Medium model low confidence | < 0.60 | Escalate to heavy |
| Heavy model response | N/A | No escalation — return as-is |
| Max escalations per request | 2 | Return best answer so far |

### 5.4.3 Confidence Evaluator

```python
@dataclass
class EvaluationResult:
    quality_score: float        # 0.0-1.0
    escalation_required: bool
    reason: str
    suggested_next_tier: Optional[str] = None


class ConfidenceEvaluator:
    """
    Phase 1: Heuristic evaluation (zero LLM calls).
    Phase 3: Optional LLM self-evaluation using cheapest fast model.
    """

    UNCERTAINTY_SIGNALS = [
        "i'm not sure", "i don't know", "cannot confirm",
        "you may want to verify", "please check", "i think",
        "might be", "could be", "possibly", "unclear to me"
    ]
    QUALITY_THRESHOLD = 0.60

    def evaluate(
        self,
        request: str,
        response: str,
        current_tier: str,
    ) -> EvaluationResult:

        uncertainty_count = sum(
            1 for signal in self.UNCERTAINTY_SIGNALS
            if signal in response.lower()
        )
        if uncertainty_count >= 2:
            return EvaluationResult(
                quality_score=0.40,
                escalation_required=True,
                reason=f"Response contains {uncertainty_count} uncertainty signals"
            )

        # Very short response to complex request
        request_words = len(request.split())
        response_words = len(response.split())
        if request_words > 20 and response_words < 30:
            return EvaluationResult(
                quality_score=0.50,
                escalation_required=True,
                reason="Response unusually short for request complexity"
            )

        return EvaluationResult(
            quality_score=0.90,
            escalation_required=False,
            reason="Response passed heuristic quality checks"
        )
```

---

## 5.5 RouterAwareLLM (LangChain Drop-in)

```python
# utils/model_router.py

from typing import List, Optional, Any
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import BaseMessage
from langchain_core.outputs import ChatResult
from pydantic import Field

class RouterAwareLLM(BaseChatModel):
    """
    LangChain-compatible BaseChatModel wrapper that routes each _generate call
    through the ModelRouter. Zero changes required to agent or subagent code.
    """
    router: Any  # ModelRouter — using Any to avoid circular import in pydantic
    agent_name: str
    agent_context: dict = Field(default_factory=dict)

    class Config:
        arbitrary_types_allowed = True

    @property
    def _llm_type(self) -> str:
        return "router-aware-llm"

    def _generate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> ChatResult:
        request_text = self._extract_request(messages)

        decision = self.router.route(
            request=request_text,
            agent_name=self.agent_name,
            agent_context=self.agent_context,
            message_history=messages,
        )

        selected_llm = decision.get_llm()
        result = selected_llm._generate(messages, stop=stop, **kwargs)

        # Evaluate and optionally escalate
        if decision.escalation_allowed:
            eval_result = self.router.evaluator.evaluate(
                request=request_text,
                response=result.generations[0].text,
                current_tier=decision.tier,
            )
            if eval_result.escalation_required:
                escalated = self.router.escalate_and_retry(
                    messages=messages,
                    current_decision=decision,
                    eval_result=eval_result,
                    kwargs={"stop": stop, **kwargs},
                )
                if escalated:
                    result = escalated

        self.router.telemetry.log(decision=decision, result=result)
        return result

    async def _agenerate(
        self,
        messages: List[BaseMessage],
        stop: Optional[List[str]] = None,
        **kwargs: Any,
    ) -> ChatResult:
        # Async version — same logic, delegates to async LLM
        request_text = self._extract_request(messages)
        decision = self.router.route(
            request=request_text,
            agent_name=self.agent_name,
            agent_context=self.agent_context,
            message_history=messages,
        )
        selected_llm = decision.get_llm()
        result = await selected_llm._agenerate(messages, stop=stop, **kwargs)
        self.router.telemetry.log(decision=decision, result=result)
        return result

    def _extract_request(self, messages: List[BaseMessage]) -> str:
        for msg in reversed(messages):
            if hasattr(msg, "content") and msg.content:
                return str(msg.content)[:500]
        return ""
```

---

## 5.6 Main Router Orchestrator

```python
class ModelRouter:
    """
    Primary entry point. Coordinates all routing sub-components.
    """

    def __init__(
        self,
        registry: ModelRegistry,
        analyzer=None,
        policy=None,
        evaluator=None,
        telemetry=None,
        budget_tier: Optional[str] = None,
    ):
        self.registry = registry
        self.analyzer = analyzer or HeuristicAnalyzer()
        self.policy = policy or RoutingPolicyEngine()
        self.evaluator = evaluator or ConfidenceEvaluator()
        self.telemetry = telemetry or RoutingTelemetry()
        self.budget_tier = budget_tier

    def route(
        self,
        request: str,
        agent_name: str,
        agent_context: dict,
        message_history: list,
    ) -> RoutingDecision:
        context = {
            "agent_name": agent_name,
            "history_tokens": len(str(message_history)) // 4,
            **agent_context,
        }
        requirements = self.analyzer.analyze(request, context)
        decision = self.policy.select(
            requirements=requirements,
            registry=self.registry,
            agent_context=agent_context,
            budget_override=self.budget_tier,
        )
        return decision

    def escalate_and_retry(
        self,
        messages,
        current_decision: RoutingDecision,
        eval_result,
        kwargs: dict,
        max_escalations: int = 2,
    ):
        tier_order = ["fast", "medium", "heavy"]
        current_idx = tier_order.index(current_decision.tier)
        escalation_count = current_decision.routing_metadata.get("escalation_count", 0)

        if escalation_count >= max_escalations or current_idx >= len(tier_order) - 1:
            return None

        next_tier = tier_order[current_idx + 1]
        candidates = self.registry.get_models_by_tier(next_tier)
        if not candidates:
            return None

        current_decision.routing_metadata["escalation_count"] = escalation_count + 1
        escalated_llm = candidates[0].get_llm()
        result = escalated_llm._generate(messages, **kwargs)
        self.telemetry.log_escalation(
            from_tier=current_decision.tier,
            to_tier=next_tier,
            reason=eval_result.reason,
        )
        return result

    def get_router_aware_llm(self, agent_name: str, agent_context: dict = {}) -> RouterAwareLLM:
        return RouterAwareLLM(
            router=self,
            agent_name=agent_name,
            agent_context=agent_context,
        )
```

---

# 6. Integration with Existing Code

## 6.1 Integration Points in `net_deepagent.py`

**Zero changes to tool definitions, prompts, or subagent logic.** The router slots in at exactly 3 points in `create_network_agent()`.

**Point 1 — Router initialisation (after credential setup, ~line 452)**
```python
from utils.credentials_helper import get_credential
ENABLE_MODEL_ROUTER = get_credential("ENABLE_MODEL_ROUTER", default="false").lower() == "true"

if ENABLE_MODEL_ROUTER:
    from utils.model_registry import ModelRegistry
    from utils.model_router import ModelRouter
    _registry = ModelRegistry.get_instance("config/model_registry.yaml")
    _router = ModelRouter(registry=_registry)
    logger.info("Dynamic Model Router enabled")
```

**Point 2 — Main agent model (~line 581)**
```python
if ENABLE_MODEL_ROUTER:
    main_model = _router.get_router_aware_llm("main_agent")
else:
    main_model = _resolve_model(main_model_name, thinking_model_mini)
```

**Point 3 — Subagent model assignment (loop ~line 679)**
```python
for _sa in subagents:
    if isinstance(_sa, dict):
        if ENABLE_MODEL_ROUTER:
            _sa["model"] = _router.get_router_aware_llm(
                agent_name=_sa.get("name", "subagent"),
                agent_context={"tools": [t.name for t in _sa.get("tools", [])]}
            )
        else:
            _sa["model"] = subagent_model
        _sa["middleware"] = [...existing middleware...]
```

## 6.2 `AVAILABLE_MODELS` Backward Compatibility

The existing `AVAILABLE_MODELS` dict is preserved unchanged. When `ENABLE_MODEL_ROUTER=false`, the system behaves exactly as before. The registry is an additive layer, not a replacement.

---

# 7. Full Interface Contracts

## 7.1 ModelRegistry

```python
class ModelRegistry:
    def get_model(self, name: str) -> Optional[ModelEntry]
    def get_all_models(self) -> List[ModelEntry]
    def get_models_by_tier(self, tier: str) -> List[ModelEntry]
    def get_models_by_tag(self, tag: str) -> List[ModelEntry]
    def register_model(self, entry: ModelEntry) -> None
    def get_llm_for_model(self, name: str) -> Optional[BaseChatModel]
```

## 7.2 ModelRouter

```python
class ModelRouter:
    def route(
        self,
        request: str,
        agent_name: str,
        agent_context: dict,
        message_history: List[BaseMessage],
    ) -> RoutingDecision

    def escalate_and_retry(
        self,
        messages: List[BaseMessage],
        current_decision: RoutingDecision,
        eval_result: EvaluationResult,
        kwargs: dict,
        max_escalations: int = 2,
    ) -> Optional[ChatResult]

    def get_router_aware_llm(
        self,
        agent_name: str,
        agent_context: dict = {},
    ) -> RouterAwareLLM
```

## 7.3 ConfidenceEvaluator

```python
class ConfidenceEvaluator:
    def evaluate(
        self,
        request: str,
        response: str,
        current_tier: str,
    ) -> EvaluationResult
```

---

# 8. Telemetry Requirements

Every routing decision is logged. Phase 1 uses `main.log`; Phase 3 persists to SQLite.

## 8.1 Telemetry Event Schema

```json
{
  "event_type": "routing_decision",
  "request_id": "uuid-v4",
  "timestamp": "2026-07-11T08:00:00Z",
  "agent_name": "LAN_subagent",
  "request_summary": "first 200 chars of request",
  "detected_domain": "network",

  "requirements": {
    "reasoning_score": 8,
    "coding_score": 2,
    "tool_use_required": true,
    "multi_step": true,
    "estimated_context_tokens": 12000
  },

  "selected_model": "gpt-5.1-medium",
  "selected_tier": "medium",
  "selection_reason": "reasoning 8 > fast cap 5; medium satisfies at lower cost than heavy",
  "selection_confidence": 0.87,

  "estimated_cost_usd": 0.024,
  "actual_input_tokens": 11800,
  "actual_output_tokens": 420,
  "actual_cost_usd": 0.027,

  "latency_ms": 1800,
  "quality_score": 0.91,
  "escalation_triggered": false,

  "alternatives_considered": [
    {"model": "gpt-5.6-terra-medium", "cap_score": 0.45, "rejected_reason": "reasoning too low"},
    {"model": "gpt-5.6-sol-high", "cap_score": 0.99, "rejected_reason": "cost not justified"}
  ]
}
```

## 8.2 Key Metrics Dashboard Targets

| Metric | Target |
|---|---|
| Fast tier usage | > 60% of requests |
| Average cost per request | Decreasing over phases |
| Escalation rate | < 15% |
| Quality score (avg) | > 0.85 |
| Routing latency overhead | < 50ms (heuristic), < 300ms (LLM analyzer) |
| Fallback-to-static rate | < 2% |

---

# 9. Learning Feedback Loop

## 9.1 Feedback Sources

| Source | Signal | Frequency |
|---|---|---|
| User thumbs up/down (UI) | Explicit quality signal | Per session |
| ConfidenceEvaluator | Automated quality score | Per request |
| Tool call success/failure | Task outcome | Per tool call |
| Escalation events | Model was insufficient | Per escalation |
| Session archiver (`utils/session_archiver.py`) | Conversation outcome | Per session |

## 9.2 Performance Database Schema (SQLite)

```sql
CREATE TABLE routing_decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_id TEXT NOT NULL,
    timestamp TEXT NOT NULL,
    agent_name TEXT,
    selected_model TEXT,
    selected_tier TEXT,
    reasoning_score_required INTEGER,
    tool_use_required BOOLEAN,
    estimated_cost_usd REAL,
    actual_cost_usd REAL,
    latency_ms INTEGER,
    quality_score REAL,
    escalation_triggered BOOLEAN,
    detected_domain TEXT
);

CREATE TABLE routing_performance (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    request_domain TEXT,
    request_keywords_hash TEXT,
    model_name TEXT,
    tier TEXT,
    success_rate REAL,
    avg_quality_score REAL,
    avg_cost_usd REAL,
    sample_count INTEGER,
    last_updated TEXT
);
```

---

# 10. File & Module Structure

```
workerxy/
├── config/
│   └── model_registry.yaml          # NEW: full model capability registry
│
├── utils/
│   ├── llm_provider.py              # EXISTING: no changes needed
│   ├── model_registry.py            # NEW: ModelRegistry, ModelEntry, ModelCapabilities
│   ├── model_router.py              # NEW: ModelRouter, RouterAwareLLM, RoutingDecision
│   ├── request_analyzer.py          # NEW: HeuristicAnalyzer, LLMAnalyzer
│   ├── routing_policy.py            # NEW: RoutingPolicyEngine
│   ├── routing_evaluator.py         # NEW: ConfidenceEvaluator, EvaluationResult
│   └── routing_telemetry.py         # NEW: RoutingTelemetry (log + SQLite)
│
├── net_deepagent.py                 # MODIFIED: 3 injection points only (feature-flagged)
│
└── tests/
    ├── test_model_registry.py       # NEW
    ├── test_request_analyzer.py     # NEW
    ├── test_routing_policy.py       # NEW
    └── test_model_router.py         # NEW: integration tests
```

All tests run in the `test_langchain_env` conda environment:
```bash
conda run -n test_langchain_env pytest tests/test_model_registry.py tests/test_routing_policy.py -v
```

---

# 11. Implementation Roadmap (Phased)

## Phase 1 — Model Registry + Heuristic Router
**Branch:** `feature/dynamic-model-router/phase1-registry`

Deliverables:
- `config/model_registry.yaml` with all current models populated (matching `AVAILABLE_MODELS`)
- `utils/model_registry.py` — ModelRegistry, ModelEntry
- `utils/request_analyzer.py` — HeuristicAnalyzer
- `utils/routing_policy.py` — RoutingPolicyEngine
- `utils/model_router.py` — ModelRouter + RouterAwareLLM (no escalation yet)
- `utils/routing_telemetry.py` — logs routing decisions to `main.log`
- Feature flag `ENABLE_MODEL_ROUTER` wiring in `net_deepagent.py` (3 points)
- All existing tests pass with flag off

**Success criteria:** Agent runs end-to-end with `ENABLE_MODEL_ROUTER=true`. Routing decisions appear in `main.log`. No regressions in existing tests.

---

## Phase 2 — LLM-Based Analyzer
**Branch:** `feature/dynamic-model-router/phase2-analyzer`

Deliverables:
- `LLMAnalyzer` using structured output on cheapest fast model
- Fallback to HeuristicAnalyzer on failure
- Benchmark: > 80% accuracy on 20 hand-labelled routing test cases

**Success criteria:** LLM analyzer routes correctly for test cases involving network troubleshooting, code generation, and simple factual Q&A.

---

## Phase 3 — Confidence Evaluation & Escalation
**Branch:** `feature/dynamic-model-router/phase3-escalation`

Deliverables:
- `ConfidenceEvaluator` in `RouterAwareLLM._generate`
- Escalation loop with 2-escalation maximum
- Telemetry writing to `routing_decisions` SQLite table

**Success criteria:** Escalation triggers correctly on known low-confidence cases. Escalation rate < 20% on test suite. No infinite loops.

---

## Phase 4 — Feedback Loop & Self-Optimisation
**Branch:** `feature/dynamic-model-router/phase4-feedback`

Deliverables:
- `routing_performance` SQLite table populated from `routing_decisions`
- Policy engine reads performance history for prior-based tier adjustment
- UI: selected model name and tier visible in session metadata panel
- Cost comparison dashboard (before/after routing)

**Success criteria:** Measurable cost reduction vs Phase 1 baseline after 200+ requests. No quality regression (avg quality_score maintained > 0.85).

---

# 12. Testing Requirements

All tests use `test_langchain_env` conda environment.

```python
# test_model_registry.py
def test_load_registry_from_yaml()
def test_get_model_by_name()
def test_get_models_by_tier()
def test_get_models_by_tag()
def test_register_custom_model()
def test_model_entry_builds_llm()  # mocked credentials

# test_request_analyzer.py
def test_heuristic_detects_heavy_reasoning()
def test_heuristic_detects_tool_required()
def test_heuristic_detects_coding()
def test_heuristic_network_domain()
def test_heuristic_cloud_domain()
def test_heuristic_fallback_general()

# test_routing_policy.py
def test_selects_fast_for_simple_request()
def test_selects_medium_for_reasoning_8()
def test_selects_heavy_for_accuracy_critical()
def test_respects_min_tier_from_agent_context()
def test_falls_back_to_heavy_on_no_match()
def test_prefers_cheaper_model_at_equal_capability()
def test_context_window_filter()

# test_model_router.py  (integration, mocked LLM calls)
def test_router_returns_routing_decision()
def test_router_aware_llm_is_langchain_compatible()
def test_escalation_triggers_on_uncertainty_signals()
def test_escalation_max_two_times()
def test_feature_flag_false_uses_static_model()
def test_router_logs_telemetry()
```

---

# 13. Future Extension

```
WorkerXY AI Control Plane
 |
 ├── Model Router          ← This feature
 |     ├── Fast LLMs
 |     ├── Medium LLMs
 |     └── Heavy LLMs
 |
 ├── Agent Router          ← Future
 |     ├── LAN Subagent
 |     ├── Cloud Subagent
 |     └── DataCenter Subagent
 |
 ├── Tool Router           ← Future
 |     ├── Network Tools
 |     ├── Cloud Tools
 |     └── Memory Tools
 |
 └── Memory Router         ← Future
       ├── Short-term
       ├── Episodic
       └── Semantic
```

The Model Router becomes the foundation of a fully autonomous WorkerXY intelligence layer where the system self-selects not just the model but ultimately the agent, skills, tools, and memory strategy for every request.

---

# 14. Decisions & Open Questions

## Resolved Decisions

| # | Decision | Resolution |
|---|---|---|
| 1 | Escalation in Phase 1 or Phase 3? | **Phase 3** — keep Phase 1 simple |
| 2 | Async analyzer? | **Yes** — async from Phase 1 |
| 3 | How is the router activated? | **`--router-enabled` CLI flag** (see Section 6.2) — explicit, visible, no invisible env state |
| 4 | What happens to `--model` / `--subagent-model` when router is enabled? | **Silently ignored** with an informational message; no error |
| 5 | Max escalations per request? | **2** (configurable per model tier in registry YAML) |
| 6 | Can agents request a minimum tier? | **Yes** — via `agent_context["min_tier"]` |
| 7 | Who updates `model_registry.yaml` when new models added? | **Same PR** as `net_deepagent.py` model additions, with cited benchmark sources |
| 8 | Registry data quality? | **Real benchmarked data only** — placeholder values not acceptable |

## Open Questions

| # | Question | Options |
|---|---|---|
| 1 | Show routing decision in the terminal UI? | Yes (Phase 4 session panel) vs. debug-log only |
| 2 | Routing telemetry retention period? | 30 days SQLite then archive vs. keep all |
| 3 | Should `--router-enabled` also suppress the model selection prompt in interactive mode? | Yes vs. show as read-only info |
| 4 | Should escalation be logged visibly to the user? | e.g. "⚡ Escalating to higher reasoning model..." in terminal |

---

# Summary

The Dynamic Model Router transforms WorkerXY from:

> User manually selects model → used for every request unchanged

to:

> WorkerXY automatically selects the cheapest model that can reliably complete each individual request

Key architectural properties:

- **Transparent** — zero changes required to agents, tools, prompts, or subagents
- **Graceful** — `--router-enabled` flag and fallback ensure no regression risk; old path untouched
- **CLI-native** — `--router-enabled` replaces manual selection, with `--bias-fast`, `--bias-cost`, `--bias-intelligence` for user control
- **Branch-isolated** — built entirely on `feature/dynamic-model-router` before merging to `main`
- **Data-driven** — `model_registry.yaml` populated with real benchmark data, not estimates
- **Observable** — every routing decision logged with full context and cost estimate
- **Phased** — heuristic router → LLM analyzer → escalation → self-optimising
- **Tested** — full unit and integration test suite in `test_langchain_env` conda env
- **Evolvable** — becomes the foundation of the WorkerXY AI Control Plane
re