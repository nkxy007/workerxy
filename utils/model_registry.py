import os
import yaml
from dataclasses import dataclass, field
from typing import Dict, List, Optional
from langchain_core.language_models.chat_models import BaseChatModel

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
    name: str                       # registry key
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
