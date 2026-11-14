import os
import yaml
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List, Optional
from langchain_core.language_models.chat_models import BaseChatModel


DEFAULT_VISION_MODEL = "gemini-3.5-flash-lite"


def get_default_vision_model() -> str:
    """Return the configured vision default from one canonical location."""
    return os.getenv("VISION_MODEL", DEFAULT_VISION_MODEL)

@dataclass
class ModelCapabilities:
    reasoning: int            # 0-10
    coding: int               # 0-10
    domain_knowledge: int     # 0-10
    context_window: int       # 0-10 (relative)
    tool_use: int             # 0-10
    structured_output: int    # 0-10
    multi_step: int           # 0-10
    vision: int = 0           # 0-10 (0 = text only, >0 = multimodal / vision capable)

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
    source: str = "builtin"         # "builtin" | "user"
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
            kwargs["reasoning_effort"] = self.reasoning_effort
        return LLMFactory.get_llm(model_name=self.api_model_name, **kwargs)


class ModelRegistry:
    """
    Singleton registry of all available LLM models.

    Load order (later overrides earlier on name collision):
      1. Built-in:  workerxy/config/model_registry.yaml  (shipped with the package)
      2. User:      ~/.net-deepagent/net-agent/config/model_registry.yaml  (user customizations)

    User entries take full precedence on key collision, enabling score/cost overrides
    without touching the project source.
    """
    _instance: Optional["ModelRegistry"] = None
    _lock: threading.Lock = threading.Lock()

    # Default built-in path (resolved against the package when absent from CWD)
    BUILTIN_CONFIG_PATH: str = "config/model_registry.yaml"

    def __init__(self, builtin_path: str = BUILTIN_CONFIG_PATH):
        self._models: Dict[str, ModelEntry] = {}
        self._builtin_path = self._resolve_builtin_path(builtin_path)
        self._reload()

    @staticmethod
    def _resolve_builtin_path(builtin_path: str) -> str:
        """Resolve WorkerXY's bundled registry independently of process CWD.

        Existing absolute paths and relative paths that exist in the caller's
        working directory retain their current behavior.  The bundled
        ``config/model_registry.yaml`` falls back to the WorkerXY package root,
        which is required when WorkerXY is embedded by the NOC application.
        """
        candidate = Path(builtin_path).expanduser()
        if candidate.is_absolute() or candidate.exists():
            return str(candidate.resolve())
        package_candidate = Path(__file__).resolve().parents[1] / candidate
        if package_candidate.exists():
            return str(package_candidate.resolve())
        return str(candidate)

    # ── Singleton ──────────────────────────────────────────────────────────────

    @classmethod
    def get_instance(cls, config_path: str = BUILTIN_CONFIG_PATH) -> "ModelRegistry":
        if cls._instance is None:
            with cls._lock:
                if cls._instance is None:
                    cls._instance = cls(config_path)
        return cls._instance

    @classmethod
    def reset_instance(cls):
        """Force reload on next get_instance() call. Called after user edits."""
        with cls._lock:
            cls._instance = None

    # ── Query API ──────────────────────────────────────────────────────────────

    def get_model(self, name: str) -> Optional[ModelEntry]:
        return self._models.get(name)

    def get_all_models(self) -> List[ModelEntry]:
        return list(self._models.values())

    def get_models_by_tier(self, tier: str) -> List[ModelEntry]:
        return [m for m in self._models.values() if m.tier == tier]

    def get_models_by_tag(self, tag: str) -> List[ModelEntry]:
        return [m for m in self._models.values() if tag in m.tags]

    def get_vision_models(self, min_score: int = 1) -> List[ModelEntry]:
        """Return all models capable of processing visual/image inputs."""
        return [
            m for m in self._models.values()
            if (m.capabilities.vision >= min_score) or ("vision" in m.tags) or ("multimodal" in m.tags)
        ]

    def is_vision_capable(self, name: str) -> bool:
        """Check if a given model by name or key is vision capable."""
        m = self.get_model(name)
        if not m:
            for entry in self._models.values():
                if entry.api_model_name == name:
                    m = entry
                    break
        if m:
            return m.capabilities.vision > 0 or "vision" in m.tags or "multimodal" in m.tags
        name_lower = name.lower()
        return any(k in name_lower for k in ["vision", "flash", "pro", "sonnet", "opus", "sol", "terra", "luna", "grok-4", "gpt-5", "fable"])

    def get_model_cost(self, name: str) -> Optional[ModelCost]:
        """Lookup ModelCost for a given model name (registry key, api_model_name, or dynamic prefix)."""
        if not name:
            return None
        m = self.get_model(name)
        if not m:
            for entry in self._models.values():
                if entry.api_model_name == name:
                    m = entry
                    break
        if not m and "__" in name:
            parts = name.split("__")
            if len(parts) >= 2:
                clean_name = parts[1]
                m = self.get_model(clean_name)
                if not m:
                    for entry in self._models.values():
                        if entry.api_model_name == clean_name:
                            m = entry
                            break
        if m:
            return m.cost
        return None

    def calculate_cost(self, model_name: str, prompt_tokens: int = 0, completion_tokens: int = 0) -> float:
        """
        Calculate total USD cost for a given model and token counts using registered baseline rates.
        Returns 0.0 if the model is unlisted or has 0 cost rates.
        """
        if not model_name or (prompt_tokens <= 0 and completion_tokens <= 0):
            return 0.0
        cost = self.get_model_cost(model_name)
        if not cost:
            return 0.0
        input_cost = (max(0, prompt_tokens) / 1_000_000.0) * cost.input_per_1m_tokens
        output_cost = (max(0, completion_tokens) / 1_000_000.0) * cost.output_per_1m_tokens
        return round(input_cost + output_cost, 6)

    def register_model(self, entry: ModelEntry):
        self._models[entry.name] = entry

    # ── User Registry Management ───────────────────────────────────────────────

    @staticmethod
    def get_user_registry_path() -> Path:
        """Returns the canonical path for the user-level registry file."""
        return Path.home() / ".net-deepagent" / "net-agent" / "config" / "model_registry.yaml"

    def add_user_model(self, registry_key: str, entry_dict: dict) -> None:
        """
        Append / overwrite a model entry in the user-level YAML file, then hot-reload.
        Creates the file (and parent dirs) if it does not exist.
        entry_dict must follow the same schema as a model entry in the built-in YAML.
        """
        user_path = self.get_user_registry_path()
        user_path.parent.mkdir(parents=True, exist_ok=True)

        if user_path.exists():
            with open(user_path) as f:
                data = yaml.safe_load(f) or {}
        else:
            data = {}

        models = data.get("models", {})
        models[registry_key] = entry_dict
        data["models"] = models

        with open(user_path, "w") as f:
            yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

        self._reload()

    def delete_user_model(self, registry_key: str) -> bool:
        """
        Remove a user-defined model from the user YAML file, then hot-reload.
        Returns True if removed, False if not found in the user registry.
        """
        user_path = self.get_user_registry_path()
        if not user_path.exists():
            return False

        with open(user_path) as f:
            data = yaml.safe_load(f) or {}

        models = data.get("models", {})
        if registry_key not in models:
            return False

        del models[registry_key]
        data["models"] = models

        with open(user_path, "w") as f:
            yaml.dump(data, f, default_flow_style=False, allow_unicode=True, sort_keys=False)

        self._reload()
        return True

    # ── Internal ───────────────────────────────────────────────────────────────

    def _reload(self) -> None:
        """Load built-in registry, then merge user registry on top."""
        self._models = {}
        # Layer 1: built-in
        if os.path.exists(self._builtin_path):
            self._load_from_yaml(self._builtin_path, source="builtin")
        # Layer 2: user overrides (silently skipped if absent)
        user_path = self.get_user_registry_path()
        if user_path.exists():
            self._load_from_yaml(str(user_path), source="user")

    def _load_from_yaml(self, path: str, source: str = "builtin") -> None:
        with open(path) as f:
            data = yaml.safe_load(f)
        if not data:
            return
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
                source=source,
            )
            self._models[name] = entry


def get_model_cost(model_name: str) -> Optional[ModelCost]:
    """Get the ModelCost for a given model name from the ModelRegistry."""
    return ModelRegistry.get_instance().get_model_cost(model_name)


def calculate_cost(model_name: str, prompt_tokens: int, completion_tokens: int) -> float:
    """Calculate estimated cost in USD for a given model and token counts."""
    return ModelRegistry.get_instance().calculate_cost(model_name, prompt_tokens, completion_tokens)
