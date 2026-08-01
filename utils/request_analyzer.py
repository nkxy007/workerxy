from dataclasses import dataclass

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
        "get", "retrieve", "connect", "ssh", "query", "status"
    ]

    def analyze(self, message: str, context: dict) -> CapabilityRequirement:
        msg_lower = message.lower()
        word_count = len(message.split())

        reasoning = sum(2 for kw in self.HEAVY_KEYWORDS if kw in msg_lower)
        reasoning = min(10, max(1, reasoning))

        coding = sum(2 for kw in self.CODE_KEYWORDS if kw in msg_lower)
        coding = min(10, max(0, coding))

        tool_required = any(kw in msg_lower for kw in self.TOOL_KEYWORDS)

        # Longer messages imply more context needed
        estimated_tokens = int(word_count * 1.3 + context.get("history_tokens", 0))

        return CapabilityRequirement(
            reasoning_score=reasoning,
            coding_score=coding,
            domain_knowledge=6 if reasoning > 5 else 3,
            estimated_context_tokens=estimated_tokens,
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

from langchain_core.messages import SystemMessage, HumanMessage
from typing import Optional
from net_deepagent_cli.communication.logger import setup_logger
logger = setup_logger("workerxy.router")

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

    def __init__(self, registry, analyzer_model: Optional[str] = None):
        """
        :param registry: The ModelRegistry instance.
        :param analyzer_model: Override the model used for analysis. Defaults to the first 'fast' tier model.
        """
        from utils.llm_provider import LLMFactory
        llm_instance = None
        model_name = None

        if analyzer_model:
            model_entry = registry.get_model(analyzer_model)
            if model_entry:
                llm_instance = model_entry.get_llm()
                model_name = model_entry.name
            elif "__" in analyzer_model or analyzer_model.startswith(("airgap", "ollama", "proxied-", "cerebras_")):
                try:
                    llm_instance = LLMFactory.get_llm(analyzer_model)
                    model_name = analyzer_model
                except Exception as e:
                    logger.warning(f"[ROUTER] Dynamic resolution for analyzer model '{analyzer_model}' failed: {e}")

        if not llm_instance:
            if analyzer_model:
                logger.warning(f"[ROUTER] Analyzer model {analyzer_model} not found in registry, falling back to fast tier default.")
            model_entry = registry.get_models_by_tier("fast")[0]
            llm_instance = model_entry.get_llm()
            model_name = model_entry.name

        self._llm = llm_instance.with_structured_output(CapabilityRequirement)
        self._fallback = HeuristicAnalyzer()
        self._model_name = model_name

    def analyze(self, message: str, context: dict) -> CapabilityRequirement:
        try:
            logger.debug(f"[ROUTER] Using {self._model_name} for LLM intelligence analysis...")
            result = self._llm.invoke([
                SystemMessage(content=self.SYSTEM_PROMPT),
                HumanMessage(content=message)
            ])
            # Ensure estimated_context_tokens is set
            word_count = len(message.split())
            estimated_tokens = int(word_count * 1.3 + context.get("history_tokens", 0))
            
            # The structured output might not populate these perfectly if it wasn't instructed
            if isinstance(result, dict):
                result = CapabilityRequirement(
                    reasoning_score=result.get("reasoning_score", 5),
                    coding_score=result.get("coding_score", 0),
                    domain_knowledge=result.get("domain_knowledge", 5),
                    estimated_context_tokens=estimated_tokens,
                    multi_step=result.get("multi_step", False),
                    tool_use_required=result.get("tool_use_required", False),
                    output_format_strict=result.get("output_format_strict", False),
                    ambiguity=result.get("ambiguity", 5),
                    accuracy_criticality=result.get("accuracy_criticality", 5),
                    detected_domain=result.get("detected_domain", "general"),
                    analysis_confidence=0.9,
                    reasoning_notes=f"LLMAnalyzer ({self._model_name}) classified request"
                )
            else:
                result.estimated_context_tokens = estimated_tokens
                result.analysis_confidence = 0.9
                result.reasoning_notes = f"LLMAnalyzer ({self._model_name}) classified request"
            
            return result
        except Exception as e:
            logger.warning(f"[ROUTER] LLMAnalyzer failed: {e}. Falling back to HeuristicAnalyzer.")
            return self._fallback.analyze(message, context)
