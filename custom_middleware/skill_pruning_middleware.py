import re
import logging
import hashlib
import json
import threading
import time
import uuid
from types import SimpleNamespace
from typing import Any, Callable, Iterable, List, Optional, Sequence, Union, cast, Awaitable
from copy import deepcopy
from dataclasses import dataclass

from langchain_core.messages import AnyMessage, BaseMessage, HumanMessage, AIMessage, ToolMessage, SystemMessage, RemoveMessage
from langchain_core.messages.utils import count_tokens_approximately
from langchain.agents.middleware import (
    AgentMiddleware, 
    SummarizationMiddleware, 
    AgentState, 
    ModelRequest, 
    ModelResponse,
    ClearToolUsesEdit,
    ContextEditingMiddleware
)
from langchain.agents.middleware.context_editing import ContextEdit
from langchain.chat_models import init_chat_model

from custom_middleware.context_management import (
    ContextBudget,
    ContextBudgetExceeded,
    ContextPolicy,
    calculate_context_budget,
    apply_context_correction,
)
from custom_middleware.context_archive import (
    ContextArchiveConflict,
    ContextArchiveError,
    ContextArchiveUnavailable,
    DurableContextArchive,
    redact_context_messages,
)
from custom_middleware.context_evidence import NOTEBOOK_MARKER
from custom_middleware import context_journal
from custom_middleware import context_usage

logger = logging.getLogger(__name__)

PORTABLE_CHECKPOINT_PROMPT = """Create a provider-neutral operational checkpoint from the conversation below.
Preserve only information needed to continue the task correctly; never include hidden reasoning.
Use these headings exactly: Objective, Constraints, Verified findings, Completed actions,
Failed attempts, Pending actions, Evidence references. Preserve identifiers, addresses,
timestamps, decisions, approvals, and unresolved work accurately. Replace credentials,
tokens, private keys, and secret values with [REDACTED]. Do not claim unverified facts.
Preserve device/command identity, collection times when known, evidence IDs and
qualifiers such as conditions, approvals and prohibitions. Do not invent evidence IDs.

Conversation to checkpoint:
{messages}
"""

PORTABLE_CHECKPOINT_HEADINGS = (
    "Objective", "Constraints", "Verified findings", "Completed actions",
    "Failed attempts", "Pending actions", "Evidence references",
)
ACTION_RECEIPT_MARKER = "[WorkerXY completed action receipts v1]"
INTERNAL_COMPACTION_TAG = "workerxy:internal"
INTERNAL_COMPACTION_KIND = "context_compaction"


def _internal_summarizer(**kwargs: Any) -> Any:
    """Create a summarizer whose model events can never become chat output.

    LangChain already labels these calls with ``lc_source=summarization``.
    The explicit WorkerXY tag and kind provide a stable contract for every
    stream consumer, including older/newer LangChain event layouts.  Apply the
    binding only after construction so SummarizationMiddleware can derive its
    token counter and model profile from the original chat model.
    """
    summarizer = SummarizationMiddleware(**kwargs)
    model = getattr(summarizer, "model", None)
    with_config = getattr(model, "with_config", None)
    if callable(with_config):
        summarizer.model = with_config(
            tags=[INTERNAL_COMPACTION_TAG, "workerxy:context-compaction"],
            metadata={"workerxy_internal_kind": INTERNAL_COMPACTION_KIND},
        )
    return summarizer


class PortableCheckpointValidationError(ContextArchiveError):
    """A model-produced checkpoint did not satisfy the portable contract."""


def _validate_portable_checkpoint(messages: Sequence[AnyMessage]) -> dict[str, int]:
    """Validate the portable handoff before any source context is discarded."""
    if not messages or len(messages) > 200:
        raise PortableCheckpointValidationError("Portable checkpoint message count is invalid")
    text = "\n".join(str(getattr(item, "content", "")) for item in messages)
    if not text.strip() or len(text.encode("utf-8")) > 262_144:
        raise PortableCheckpointValidationError("Portable checkpoint size is invalid")
    positions: list[int] = []
    for heading in PORTABLE_CHECKPOINT_HEADINGS:
        label = re.escape(heading)
        match = re.search(
            rf"(?im)^[ \t]*(?:#{{1,6}}[ \t]*)?(?:{label}|\*\*{label}[ \t]*:?\*\*|__{label}[ \t]*:?__)[ \t]*:?[ \t]*(?:\S.*)?$",
            text,
        )
        if match is None:
            raise PortableCheckpointValidationError(f"Portable checkpoint is missing heading: {heading}")
        positions.append(match.start())
    if positions != sorted(positions):
        raise PortableCheckpointValidationError("Portable checkpoint headings are out of order")
    return {
        "checkpoint_sections": len(PORTABLE_CHECKPOINT_HEADINGS),
        "checkpoint_bytes": len(text.encode("utf-8")),
    }


@dataclass(frozen=True)
class _CompactionGeneration:
    """A content-addressed portable checkpoint committed for one conversation."""

    generation: int
    source_count: int
    source_digest: str
    compacted_messages: tuple[AnyMessage, ...]
    durable: bool = False
    segment_id: str = ""
    checkpoint_checksum: str = ""


@dataclass(frozen=True)
class _ProviderCompactionGeneration:
    """Process-local opaque state for one exact provider/model lineage.

    The portable generation remains the durable source of truth. Provider
    output is an optional acceleration and is discarded on restart or model
    switch rather than being decoded or sent to another provider.
    """

    provider: str
    api_model_name: str
    portable_generation: int
    source_message_count: int
    source_digest: str
    compacted_messages: tuple[AnyMessage, ...]
    item_count: int


def _message_fingerprint(message: Any) -> dict[str, Any]:
    if isinstance(message, BaseMessage):
        return {
            "type": getattr(message, "type", type(message).__name__),
            "content": message.content,
            "name": getattr(message, "name", None),
            "tool_call_id": getattr(message, "tool_call_id", None),
            "tool_calls": getattr(message, "tool_calls", None),
        }
    if isinstance(message, dict):
        return {
            "type": message.get("role") or message.get("type"),
            "content": message.get("content"),
            "name": message.get("name"),
            "tool_call_id": message.get("tool_call_id"),
            "tool_calls": message.get("tool_calls"),
        }
    return {"type": type(message).__name__, "content": str(message)}


def _messages_digest(messages: Sequence[Any]) -> str:
    encoded = json.dumps(
        [_message_fingerprint(item) for item in messages],
        sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str,
    )
    return hashlib.sha256(encoded.encode("utf-8")).hexdigest()


def _receipt_safe_value(value: Any, key: str = "") -> Any:
    if key and re.search(
        r"(?i)(password|secret|token|credential|cookie|authorization|api[_-]?key|private[_-]?key)",
        key,
    ):
        return "[REDACTED]"
    if isinstance(value, dict):
        return {
            str(item_key): _receipt_safe_value(item_value, str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, (list, tuple)):
        return [_receipt_safe_value(item) for item in value]
    if isinstance(value, str):
        return re.sub(
            r"(?i)\b(password|secret|token|api[_-]?key|authorization)\s*[:=]\s*([^\s,;]+)",
            r"\1=[REDACTED]", value,
        )
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return str(value)


def _bounded_receipt_text(value: Any, maximum: int = 300) -> str:
    if isinstance(value, str):
        text = value
    else:
        text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    text = re.sub(r"\s+", " ", text).strip() or "Completed without output"
    if len(text) <= maximum:
        return text
    return f"{text[:140]} ...[receipt excerpt]... {text[-120:]}"


def _canonical_tool_arguments(value: Any) -> str:
    safe = _receipt_safe_value(value if isinstance(value, dict) else {})
    encoded = json.dumps(safe, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return encoded[:2_000]


def _extract_action_receipts(messages: Sequence[AnyMessage]) -> list[dict[str, str]]:
    """Extract only completed tool-call/result pairs plus validated prior markers."""
    receipts: list[dict[str, str]] = []
    pending: dict[str, tuple[str, str]] = {}
    for message in messages:
        if isinstance(message, SystemMessage) and isinstance(message.content, str):
            if message.content.startswith(ACTION_RECEIPT_MARKER):
                try:
                    payload = message.content[len(ACTION_RECEIPT_MARKER):].strip().splitlines()[0]
                    decoded = json.loads(payload)
                except (TypeError, ValueError, json.JSONDecodeError):
                    decoded = []
                if isinstance(decoded, list):
                    for item in decoded:
                        if not isinstance(item, dict):
                            continue
                        required = {"tool_name", "arguments", "result", "result_sha256"}
                        if required <= set(item) and re.fullmatch(r"[a-f0-9]{64}", str(item["result_sha256"])):
                            receipts.append({key: str(item[key]) for key in required})
            continue
        if isinstance(message, AIMessage):
            for call in list(getattr(message, "tool_calls", None) or []):
                call_id = str(call.get("id") or "")
                name = str(call.get("name") or "")
                if call_id and name:
                    pending[call_id] = (name[:128], _canonical_tool_arguments(call.get("args") or {}))
            continue
        if isinstance(message, ToolMessage):
            call_id = str(getattr(message, "tool_call_id", "") or "")
            if call_id not in pending or getattr(message, "status", "success") == "error":
                continue
            name, arguments = pending.pop(call_id)
            result = _bounded_receipt_text(_receipt_safe_value(message.content))
            receipts.append({
                "tool_name": name,
                "arguments": arguments,
                "result": result,
                "result_sha256": hashlib.sha256(result.encode("utf-8")).hexdigest(),
            })
    deduplicated: dict[tuple[str, str, str], dict[str, str]] = {}
    for receipt in receipts:
        key = (receipt["tool_name"], receipt["arguments"], receipt["result_sha256"])
        deduplicated[key] = receipt
    return list(deduplicated.values())[-32:]


def _attach_action_receipts(
    compacted: Sequence[AnyMessage], source: Sequence[AnyMessage],
) -> list[AnyMessage]:
    receipts = _extract_action_receipts(source)
    if not receipts:
        return list(compacted)
    marker = SystemMessage(content=(
        f"{ACTION_RECEIPT_MARKER}\n"
        + json.dumps(receipts, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
        + "\nThese are runtime-validated completed tool results. Do not execute an identical "
          "action again during an internal retry or restart continuation; reuse its result."
    ))
    return [*compacted, marker]

class PruneSkillsEdit(ContextEdit):
    """Context edit strategy to prune old messages containing skill information."""
    
    def __init__(
        self, 
        trigger_tokens: int, 
        keep_recent: int = 1, 
        skill_pattern: str = r"\[SKILL INFO\]|<skill>|Loaded skill:"
    ):
        """
        Initialize PruneSkillsEdit.
        
        Args:
            trigger_tokens: Token count threshold to trigger pruning.
            keep_recent: Number of most recent skill messages to keep.
            skill_pattern: Regex pattern to identify skill-related messages.
        """
        self.trigger_tokens = trigger_tokens
        self.keep_recent = keep_recent
        self.skill_pattern = re.compile(skill_pattern, re.IGNORECASE)

    def apply(self, messages: List[AnyMessage], count_tokens: Callable[[Sequence[BaseMessage]], int]) -> None:
        """Apply the pruning logic to the messages list."""
        current_tokens = count_tokens(messages)
        if current_tokens <= self.trigger_tokens:
            return

        # Find indices of messages containing skill info
        skill_indices = []
        for i, msg in enumerate(messages):
            content = str(msg.content)
            if self.skill_pattern.search(content):
                skill_indices.append(i)

        if len(skill_indices) <= self.keep_recent:
            return

        # Indices to remove (all but the most recent `keep_recent`)
        to_remove = skill_indices[:-self.keep_recent]
        
        logger.info(f"Pruning {len(to_remove)} old skill messages. Context tokens: {current_tokens}")
        
        # Remove in reverse order to preserve indices
        for i in reversed(to_remove):
            messages.pop(i)

class AdvancedContextMiddleware(AgentMiddleware):
    """
    Advanced context management middleware that combines skill pruning, 
    tool output removal, and summarization.
    
    This middleware monitors the conversation context size and triggers pruning
    and summarization when the token count reaches a configurable threshold 
    (defaulting to 85% of the model's maximum context capacity).

    Usage:
    ------
    To attach this middleware to an agent, pass it in the `middleware` list during
    agent initialization:

    ```python
    from custom_middleware.skill_pruning_middleware import AdvancedContextMiddleware
    
    # 1. Define your primary model's max context limit (e.g., 200,000)
    # 2. Add AdvancedContextMiddleware to the agent's middleware stack
    agent = create_agent(
        model=primary_model,
        tools=your_tools,
        middleware=[
            AdvancedContextMiddleware(
                max_tokens=200000,   # Required: Max context of your primary model
                trigger_ratio=0.85,  # Optional: Trigger at 85% capacity
                keep_skills=1,       # Optional: Keep 1 most recent skill info msg
                keep_tool_uses=3     # Optional: Keep 3 most recent tool results
            )
        ]
    )
    ```

    Inputs:
    -------
    - max_tokens (int): The absolute token limit of your primary LLM.
    - trigger_ratio (float): The percentage (0.0 to 1.0) of max_tokens that 
      triggers context cleaning. Default is 0.85.
    - keep_skills (int): Number of most recent skill-loading messages to persist. 
      Older ones are pruned first. Default is 1.
    - keep_tool_uses (int): Number of most recent tool results to keep in context. 
      Older tool outputs are cleared after pruning skills. Default is 3.
    - summarize_model (BaseChatModel | str, optional): The model used to generate 
      summaries of pruned conversation history. Defaults to "gpt-5.6-terra-medium".
    - token_count_method (str): Method to count tokens ("approximate" or "model"). 
      Default is "approximate".
    """
    
    def __init__(
        self, 
        max_tokens: int, 
        trigger_ratio: float = 0.85,
        keep_skills: int = 1,
        keep_tool_uses: int = 3,
        summarize_model: Optional[Union[Any, str]] = "gpt-5.6-terra-medium",
        token_count_method: str = "approximate",
        strategy: Optional[str] = None,
        spill_trigger_ratio: float = 0.60,
        compact_trigger_ratio: float = 0.75,
        critical_ratio: float = 0.88,
        target_ratio: float = 0.50,
        output_reserve_tokens: int = 8192,
        reasoning_reserve_tokens: int = 8192,
        tool_prompt_reserve_tokens: int = 4096,
        minimum_safety_margin_tokens: int = 4096,
        recent_message_count: int = 20,
        archive_enabled: bool = True,
        archive_retention_hours: int = 168,
        archive_max_session_bytes: int = 33554432,
        openai_state_mode: str = "stateless_compaction",
        minimum_reclaim_ratio: float = 0.10,
        minimum_reclaim_tokens: int = 2048,
    ):
        """
        Initialize the AdvancedContextMiddleware.
        
        Args:
            max_tokens: The maximum context window of the model.
            trigger_ratio: The ratio of max_tokens at which to trigger context editing (0-1).
            keep_skills: Number of recent skill messages to preserve.
            keep_tool_uses: Number of recent tool uses to preserve.
            summarize_model: Model instance or string name to use for summarization. 
                             Defaults to "gpt-5.6-terra-medium".
            token_count_method: Method to count tokens ("approximate" or "model").
        """
        super().__init__()
        self.max_tokens = max_tokens
        self.trigger_tokens = int(max_tokens * trigger_ratio)
        self.token_count_method = token_count_method
        # Existing middleware JSON omits ``strategy``.  That remains a strict
        # legacy mode until a reviewed policy opts into the 11.15 contract,
        # preserving native CLI/TUI behavior during rollout.
        self.context_policy = ContextPolicy(
            strategy=strategy or "hybrid",
            spill_trigger_ratio=spill_trigger_ratio,
            compact_trigger_ratio=compact_trigger_ratio,
            critical_ratio=critical_ratio,
            target_ratio=target_ratio,
            output_reserve_tokens=output_reserve_tokens,
            reasoning_reserve_tokens=reasoning_reserve_tokens,
            tool_prompt_reserve_tokens=tool_prompt_reserve_tokens,
            minimum_safety_margin_tokens=minimum_safety_margin_tokens,
            recent_message_count=recent_message_count,
            keep_skills=keep_skills,
            keep_tool_uses=keep_tool_uses,
            archive_enabled=archive_enabled,
            archive_retention_hours=archive_retention_hours,
            archive_max_session_bytes=archive_max_session_bytes,
            openai_state_mode=openai_state_mode,
            minimum_reclaim_ratio=minimum_reclaim_ratio,
            minimum_reclaim_tokens=minimum_reclaim_tokens,
        )
        self.context_policy_enabled = strategy is not None
        self.last_budget: Optional[ContextBudget] = None
        self.last_compaction: Optional[dict[str, Any]] = None
        self._compaction_generations: dict[str, _CompactionGeneration] = {}
        self._compaction_generation_order: list[str] = []
        self._provider_compaction_generations: dict[
            tuple[str, str, str], _ProviderCompactionGeneration
        ] = {}
        self._provider_compaction_generation_order: list[tuple[str, str, str]] = []
        self._compaction_generation_lock = threading.RLock()
        self.context_archive: Optional[DurableContextArchive] = None
        self.context_archive_status = "disabled"
        if self.context_policy_enabled and archive_enabled:
            secret = DurableContextArchive.available_secret()
            if secret:
                try:
                    self.context_archive = DurableContextArchive(
                        secret=secret,
                        retention_hours=archive_retention_hours,
                        max_scope_bytes=archive_max_session_bytes,
                    )
                    self.context_archive.cleanup()
                    self.context_archive_status = "available"
                except ContextArchiveError as exc:
                    self.context_archive_status = f"unavailable:{type(exc).__name__}"
                    logger.error("Encrypted context archive is unavailable: %s", exc)
            else:
                self.context_archive_status = "key_unavailable"
                logger.warning(
                    "Encrypted context archive disabled: WORKERXY_CONTEXT_ARCHIVE_KEY is unavailable"
                )
        
        self._usage_feedback = context_usage.UsageFeedback(self.context_archive)
        # Internal middlewares we compose
        self.context_editor = ContextEditingMiddleware(
            edits=[
                PruneSkillsEdit(trigger_tokens=self.trigger_tokens, keep_recent=keep_skills),
                ClearToolUsesEdit(trigger=self.trigger_tokens, keep=keep_tool_uses)
            ],
            token_count_method=token_count_method
        )
        
        # Resolve summarization model
        if isinstance(summarize_model, str):
            try:
                from utils.llm_provider import LLMFactory
                summarize_model = LLMFactory.get_llm(summarize_model)
            except Exception as e:
                logger.warning(f"Failed to initialize summarize_model '{summarize_model}': {e}. Summarization disabled.")
                summarize_model = None

        self.summarize_model = summarize_model
        self.summarizer = None
        if summarize_model:
            # Summarize when we hit the trigger, keep 20 most recent messages as context
            self.summarizer = _internal_summarizer(
                model=summarize_model,
                trigger=("tokens", self.trigger_tokens),
                keep=("messages", 20) 
            )

    def _native_compaction(self, budget: ContextBudget) -> bool:
        return bool(
            self.context_policy.strategy in {"hybrid", "provider_native_preferred"}
            and budget.provider == "openai"
            and budget.use_responses_api
        )

    @staticmethod
    def _compatible_previous_response(
        messages: Sequence[AnyMessage], budget: ContextBudget,
    ) -> bool:
        """Only thread from the latest response when its exact lineage matches."""
        for message in reversed(messages):
            metadata = getattr(message, "response_metadata", None)
            if not isinstance(metadata, dict) or not metadata.get("id"):
                continue
            return bool(
                metadata.get("model_provider") == "openai"
                and str(metadata.get("model_name") or metadata.get("model") or "")
                == budget.api_model_name
            )
        return False

    @staticmethod
    def _clone_openai_model(model: Any, *, use_previous_response_id: bool) -> Any:
        """Configure LangChain's Responses adapter without mutating registry singletons."""
        updates = {
            "use_responses_api": True,
            "output_version": "responses/v1",
            "use_previous_response_id": use_previous_response_id,
        }
        if hasattr(model, "model_copy"):
            return model.model_copy(update=updates)
        if hasattr(model, "copy"):
            return model.copy(update=updates)
        return model

    def _configure_native_request(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        """Attach automatic Responses compaction after a portable checkpoint exists."""
        settings = dict(request.model_settings or {})
        settings["context_management"] = [{
            "type": "compaction",
            "compact_threshold": max(1_000, budget.compact_threshold_tokens),
        }]
        state = dict(request.state or {})
        if self.context_policy.openai_state_mode == "previous_response_id":
            compatible = self._compatible_previous_response(request.messages, budget)
            model = self._clone_openai_model(
                request.model, use_previous_response_id=compatible,
            )
            # Server-threaded mode is explicitly opt-in and necessarily stored.
            # A model/provider change starts a new chain from the portable
            # checkpoint instead of reusing an incompatible response ID.
            settings["store"] = True
            state["workerxy_provider_context"] = {
                "status": "threaded_continuation" if compatible else "threaded_new_chain",
                "provider": budget.provider,
                "api_model_name": budget.api_model_name,
                "api_mode": "responses_threaded",
            }
            return request.override(
                model=model, model_settings=settings, state=state,
            )
        model = self._clone_openai_model(
            request.model, use_previous_response_id=False,
        )
        settings["store"] = False
        state["workerxy_provider_context"] = {
            "status": "automatic_compaction_configured",
            "provider": budget.provider,
            "api_model_name": budget.api_model_name,
            "api_mode": "responses_stateless",
        }
        return request.override(model=model, model_settings=settings, state=state)

    @staticmethod
    def _conversation_key(request: ModelRequest) -> str:
        """Resolve a stable, owner-scoped thread key without changing callers."""
        branch_material = [request.system_message] if request.system_message is not None else []
        branch = _messages_digest(branch_material)[:16] if branch_material else "default"
        try:
            from langgraph.config import get_config

            configurable = (get_config() or {}).get("configurable") or {}
            thread_id = str(configurable.get("thread_id") or "").strip()
            if thread_id:
                return f"thread:{thread_id}:branch:{branch}"
        except Exception:
            pass
        state = request.state or {}
        for field in ("thread_id", "session_id", "conversation_id"):
            value = str(state.get(field) or "").strip() if isinstance(state, dict) else ""
            if value:
                return f"state:{field}:{value}:branch:{branch}"
        # Native CLI/TUI clients historically do not provide a thread ID. A
        # content-addressed root keeps their conversations isolated while
        # preserving their existing invocation contract.
        if request.messages:
            return f"local:{_messages_digest(request.messages[:1])}:branch:{branch}"
        return ""

    def _remember_generation(self, key: str, generation: _CompactionGeneration) -> None:
        if not key:
            return
        with self._compaction_generation_lock:
            current = self._compaction_generations.get(key)
            if current and current.source_count > generation.source_count:
                return
            self._compaction_generations[key] = generation
            if key in self._compaction_generation_order:
                self._compaction_generation_order.remove(key)
            self._compaction_generation_order.append(key)
            while len(self._compaction_generation_order) > 512:
                expired = self._compaction_generation_order.pop(0)
                self._compaction_generations.pop(expired, None)

    def _remember_provider_generation(
        self, key: str, generation: _ProviderCompactionGeneration,
    ) -> None:
        if not key:
            return
        provider_key = (key, generation.provider, generation.api_model_name)
        with self._compaction_generation_lock:
            self._provider_compaction_generations[provider_key] = generation
            if provider_key in self._provider_compaction_generation_order:
                self._provider_compaction_generation_order.remove(provider_key)
            self._provider_compaction_generation_order.append(provider_key)
            while len(self._provider_compaction_generation_order) > 512:
                expired = self._provider_compaction_generation_order.pop(0)
                self._provider_compaction_generations.pop(expired, None)

    @staticmethod
    def _message_provider_identity(message: AnyMessage) -> tuple[str, str]:
        metadata = getattr(message, "response_metadata", None)
        if not isinstance(metadata, dict):
            return "", ""
        return (
            str(metadata.get("model_provider") or ""),
            str(metadata.get("model_name") or metadata.get("model") or ""),
        )

    @staticmethod
    def _contains_provider_opaque_block(message: AnyMessage) -> bool:
        content = getattr(message, "content", None)
        return bool(
            isinstance(content, list)
            and any(
                isinstance(block, dict)
                and block.get("type") in {"compaction", "reasoning"}
                for block in content
            )
        )

    def _drop_incompatible_provider_state(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        """Never forward OpenAI-opaque blocks across a provider/model boundary."""
        cleaned: list[AnyMessage] = []
        dropped = 0
        compatible_items = 0
        for message in request.messages:
            content = getattr(message, "content", None)
            if not isinstance(content, list) or not self._contains_provider_opaque_block(message):
                cleaned.append(message)
                continue
            provider, model_name = self._message_provider_identity(message)
            compatible = (
                budget.provider == "openai"
                and budget.use_responses_api
                and provider == "openai"
                and model_name == budget.api_model_name
            )
            if compatible:
                cleaned.append(message)
                compatible_items += 1
                continue
            retained = [
                deepcopy(block) for block in content
                if not (
                    isinstance(block, dict)
                    and block.get("type") in {"compaction", "reasoning"}
                )
            ]
            dropped += len(content) - len(retained)
            if retained or getattr(message, "tool_calls", None):
                copied = message.model_copy(update={"content": retained})
                cleaned.append(copied)
        if not dropped and not compatible_items:
            return request
        state = dict(request.state or {})
        settings = dict(request.model_settings or {})
        model = request.model
        if dropped:
            if self.context_archive is not None:
                self.context_archive.record_point(self._conversation_key(request), 'provider_lineage_closed',
                    {'count':dropped, 'provider':budget.provider, 'model_registry_key':budget.model_registry_key},
                    context=(request.state or {}).get('workerxy_context_runtime'))
            state["workerxy_provider_context"] = {
                "status": "incompatible_state_dropped",
                "dropped_item_count": dropped,
                "selected_provider": budget.provider,
                "selected_model": budget.api_model_name,
            }
            logger.info(
                "Dropped %s incompatible provider-opaque context items for %s/%s",
                dropped, budget.provider, budget.api_model_name,
            )
        else:
            # Opaque compaction items are only replayable through the exact
            # OpenAI Responses adapter that produced them.
            model = self._clone_openai_model(model, use_previous_response_id=False)
            settings["store"] = False
            state["workerxy_provider_context"] = {
                "status": "compatible_state_replayed",
                "provider": budget.provider,
                "api_model_name": budget.api_model_name,
                "opaque_message_count": compatible_items,
            }
        return request.override(
            model=model, messages=cleaned, state=state, model_settings=settings,
        )

    def _apply_provider_generation(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        if budget.provider != "openai" or not budget.use_responses_api:
            return request
        lineage = (request.state or {}).get("workerxy_context_lineage") or {}
        key = str(lineage.get("conversation_key") or "")
        provider_key = (key, budget.provider, budget.api_model_name)
        with self._compaction_generation_lock:
            generation = self._provider_compaction_generations.get(provider_key)
        if generation is None:
            return request
        portable_generation = int(lineage.get("base_generation") or 0)
        if portable_generation != generation.portable_generation:
            return request
        messages = list(request.messages)
        if len(messages) < generation.source_message_count:
            return request
        source = messages[:generation.source_message_count]
        if _messages_digest(source) != generation.source_digest:
            return request
        effective = [
            *deepcopy(list(generation.compacted_messages)),
            *messages[generation.source_message_count:],
        ]
        state = dict(request.state or {})
        state["workerxy_provider_context"] = {
            "status": "standalone_generation_reused",
            "provider": generation.provider,
            "api_model_name": generation.api_model_name,
            "portable_generation": generation.portable_generation,
            "opaque_item_count": generation.item_count,
        }
        settings = dict(request.model_settings or {})
        settings["store"] = False
        return request.override(
            model=self._clone_openai_model(
                request.model, use_previous_response_id=False,
            ),
            messages=effective,
            state=state,
            model_settings=settings,
        )

    def _apply_committed_generation(self, request: ModelRequest) -> ModelRequest:
        key = self._conversation_key(request)
        raw_messages = list(request.messages)
        with self._compaction_generation_lock:
            generation = self._compaction_generations.get(key)
        if generation is None and key and self.context_archive is not None:
            try:
                durable = self.context_archive.load_active(key)
                if durable is not None:
                    generation = _CompactionGeneration(
                        generation=durable.generation,
                        source_count=durable.source_count,
                        source_digest=durable.source_digest,
                        compacted_messages=durable.compacted_messages,
                        durable=True, segment_id=durable.segment_id,
                        checkpoint_checksum=durable.checkpoint_checksum,
                    )
                    self._remember_generation(key, generation)
                    self.context_archive.record_point(key, 'context_recovery_reconciled',
                        {'generation':durable.generation, 'outcome':'committed', 'reason':'checkpoint_loaded'},
                        context=(request.state or {}).get('workerxy_context_runtime'))
            except ContextArchiveError as exc:
                logger.error("Durable context recovery failed closed: %s", exc)
        state = dict(request.state or {})
        state["workerxy_context_lineage"] = {
            "conversation_key": key,
            "raw_source_count": len(raw_messages),
            "raw_source_digest": _messages_digest(raw_messages),
            "base_generation": generation.generation if generation else 0,
            "checkpoint_applied": False,
            "suffix_message_count": 0,
            "durable_checkpoint": bool(generation and generation.durable),
        }
        if generation and len(raw_messages) >= generation.source_count:
            prefix = raw_messages[:generation.source_count]
            if _messages_digest(prefix) == generation.source_digest:
                suffix = raw_messages[generation.source_count:]
                effective = [*deepcopy(list(generation.compacted_messages)), *suffix]
                state["workerxy_context_lineage"]["checkpoint_applied"] = True
                state["workerxy_context_lineage"]["suffix_message_count"] = (
                    len(raw_messages) - generation.source_count
                )
                state["workerxy_context_lineage"]["replay_guard_active"] = not any(
                    isinstance(message, HumanMessage) for message in suffix
                )
                state["workerxy_context_lineage"]["raw_source_digest"] = _messages_digest(raw_messages)
                logger.info(
                    "Reused committed context generation=%s source_messages=%s suffix_messages=%s",
                    generation.generation, generation.source_count,
                    len(raw_messages) - generation.source_count,
                )
                return request.override(messages=effective, state=state)
        return request.override(state=state)

    def _portable_target(self, budget: ContextBudget) -> int:
        """Return the history portion of the provider-neutral target budget."""
        fixed = budget.protected_prompt_tokens + budget.tool_schema_tokens
        return max(256, budget.target_tokens - fixed)

    @staticmethod
    def _materialize_summary_update(updates: Optional[dict[str, Any]]) -> Optional[list[AnyMessage]]:
        if not updates or not isinstance(updates.get("messages"), list):
            return None
        messages = [item for item in updates["messages"] if not isinstance(item, RemoveMessage)]
        if not messages:
            return None
        first = messages[0]
        if isinstance(first, HumanMessage) and str(first.content).startswith(
            "Here is a summary of the conversation to date:\n\nError generating summary:"
        ):
            return None
        return messages

    def _compaction_metadata(
        self, budget: ContextBudget, before: int, after: int, applied: bool, reason: str,
        *, generation: int = 0, parent_generation: int = 0,
        durable: bool = False, segment_id: str = "", checkpoint_checksum: str = "",
        archive_status: str = "",
    ) -> dict[str, Any]:
        return {
            "contract_version": budget.contract_version,
            "provider": budget.provider,
            "model_registry_key": budget.model_registry_key,
            # Optional provider-native state is recorded separately in
            # ``workerxy_provider_context``.
            "strategy": "portable_summary",
            "before_tokens": before,
            "after_tokens": after,
            "reclaimed_tokens": max(0, before - after),
            "applied": applied,
            "reason": reason,
            "generation": generation,
            "parent_generation": parent_generation,
            "durable": durable,
            "segment_id": segment_id,
            "checkpoint_checksum": checkpoint_checksum,
            "checkpoint_validated": bool(applied and generation > 0),
            "archive_status": archive_status or self.context_archive_status,
        }

    def _commit_compaction(
        self, request: ModelRequest, compacted: list[AnyMessage], before_tokens: int,
    ) -> tuple[int, int, bool, str, str]:
        lineage = (request.state or {}).get("workerxy_context_lineage") or {}
        key = str(lineage.get("conversation_key") or "")
        parent = int(lineage.get("base_generation") or 0)
        source_count = int(lineage.get("raw_source_count") or len(request.messages))
        source_digest = str(lineage.get("raw_source_digest") or _messages_digest(request.messages))
        generation_number = parent + 1
        durable = False
        segment_id = ""
        checkpoint_checksum = ""
        _validate_portable_checkpoint(compacted)
        if self.context_policy.archive_enabled:
            if self.context_archive is None:
                raise ContextArchiveUnavailable(
                    "Encrypted archive key/storage unavailable; refusing destructive compaction"
                )
            committed = self.context_archive.commit(
                conversation_key=key, expected_parent=parent,
                source_count=source_count, source_digest=source_digest,
                compacted_messages=compacted, archived_messages=request.messages,
                token_count=before_tokens,
                journal_operation=(request.state or {}).get('_workerxy_context_operation'),
                max_checkpoint_tokens=before_tokens - max(
                    self.context_policy.minimum_reclaim_tokens,
                    int(before_tokens * self.context_policy.minimum_reclaim_ratio),
                ),
            )
            generation_number = committed.generation
            durable = True
            segment_id = committed.segment_id
            checkpoint_checksum = committed.checkpoint_checksum
            compacted[:] = committed.compacted_messages
        self._remember_generation(key, _CompactionGeneration(
            generation=generation_number,
            source_count=source_count,
            source_digest=source_digest,
            compacted_messages=tuple(deepcopy(compacted)),
            durable=durable, segment_id=segment_id,
            checkpoint_checksum=checkpoint_checksum,
        ))
        return generation_number, parent, durable, segment_id, checkpoint_checksum

    def _compact_sync(self, request: ModelRequest, budget: ContextBudget) -> ModelRequest:
        before = count_tokens_approximately(request.messages)
        if self.summarize_model is None:
            metadata = self._compaction_metadata(budget, before, before, False, "summarizer_unavailable")
            self.last_compaction = metadata
            return request.override(state={**dict(request.state or {}), "workerxy_context_compaction": metadata})
        summarizer = _internal_summarizer(
            model=self.summarize_model,
            trigger=("tokens", 1),
            keep=("tokens", self._portable_target(budget)),
            summary_prompt=PORTABLE_CHECKPOINT_PROMPT,
            trim_tokens_to_summarize=None,
        )
        updates = summarizer.before_model({"messages": request.messages}, request.runtime)
        compacted = self._materialize_summary_update(updates)
        if compacted is not None:
            compacted = list(redact_context_messages(compacted))
            compacted = _attach_action_receipts(compacted, request.messages)
        after = count_tokens_approximately(compacted or request.messages)
        minimum = max(
            self.context_policy.minimum_reclaim_tokens,
            int(before * self.context_policy.minimum_reclaim_ratio),
        )
        applied = compacted is not None and before - after >= minimum
        durable = False
        segment_id = ""
        checkpoint_checksum = ""
        parent = int(((request.state or {}).get("workerxy_context_lineage") or {}).get("base_generation") or 0)
        generation = 0
        reason = "threshold_reached" if applied else "minimum_reclaim_not_met"
        if applied:
            try:
                generation, parent, durable, segment_id, checkpoint_checksum = self._commit_compaction(request, compacted, before)
                after = count_tokens_approximately(compacted)
            except ContextArchiveError as exc:
                logger.error("Context compaction failed closed before archive commit: %s", exc)
                applied = False
                after = before
                reason = (
                    "checkpoint_validation_failed"
                    if isinstance(exc, PortableCheckpointValidationError)
                    else "archive_commit_failed"
                )
        metadata = self._compaction_metadata(
            budget, before, after if applied else before, applied,
            reason,
            generation=generation, parent_generation=parent,
            durable=durable, segment_id=segment_id,
            checkpoint_checksum=checkpoint_checksum,
            archive_status=self.context_archive_status,
        )
        self.last_compaction = metadata
        logger.info("Context compaction %s", metadata)
        state = {**dict(request.state or {}), "workerxy_context_compaction": metadata}
        if applied:
            lineage = dict(state.get("workerxy_context_lineage") or {})
            lineage.update({
                "base_generation": generation,
                "suffix_message_count": 0,
                "replay_guard_active": False,
                "durable_checkpoint": durable,
            })
            state["workerxy_context_lineage"] = lineage
        return request.override(messages=compacted if applied else request.messages, state=state)

    async def _compact_async(self, request: ModelRequest, budget: ContextBudget) -> ModelRequest:
        before = count_tokens_approximately(request.messages)
        if self.summarize_model is None:
            metadata = self._compaction_metadata(budget, before, before, False, "summarizer_unavailable")
            self.last_compaction = metadata
            return request.override(state={**dict(request.state or {}), "workerxy_context_compaction": metadata})
        summarizer = _internal_summarizer(
            model=self.summarize_model,
            trigger=("tokens", 1),
            keep=("tokens", self._portable_target(budget)),
            summary_prompt=PORTABLE_CHECKPOINT_PROMPT,
            trim_tokens_to_summarize=None,
        )
        updates = await summarizer.abefore_model({"messages": request.messages}, request.runtime)
        compacted = self._materialize_summary_update(updates)
        if compacted is not None:
            compacted = list(redact_context_messages(compacted))
            compacted = _attach_action_receipts(compacted, request.messages)
        after = count_tokens_approximately(compacted or request.messages)
        minimum = max(
            self.context_policy.minimum_reclaim_tokens,
            int(before * self.context_policy.minimum_reclaim_ratio),
        )
        applied = compacted is not None and before - after >= minimum
        durable = False
        segment_id = ""
        checkpoint_checksum = ""
        parent = int(((request.state or {}).get("workerxy_context_lineage") or {}).get("base_generation") or 0)
        generation = 0
        reason = "threshold_reached" if applied else "minimum_reclaim_not_met"
        if applied:
            try:
                generation, parent, durable, segment_id, checkpoint_checksum = self._commit_compaction(request, compacted, before)
                after = count_tokens_approximately(compacted)
            except ContextArchiveError as exc:
                logger.error("Context compaction failed closed before archive commit: %s", exc)
                applied = False
                after = before
                reason = (
                    "checkpoint_validation_failed"
                    if isinstance(exc, PortableCheckpointValidationError)
                    else "archive_commit_failed"
                )
        metadata = self._compaction_metadata(
            budget, before, after if applied else before, applied,
            reason,
            generation=generation, parent_generation=parent,
            durable=durable, segment_id=segment_id,
            checkpoint_checksum=checkpoint_checksum,
            archive_status=self.context_archive_status,
        )
        self.last_compaction = metadata
        logger.info("Context compaction %s", metadata)
        state = {**dict(request.state or {}), "workerxy_context_compaction": metadata}
        if applied:
            lineage = dict(state.get("workerxy_context_lineage") or {})
            lineage.update({
                "base_generation": generation,
                "suffix_message_count": 0,
                "replay_guard_active": False,
                "durable_checkpoint": durable,
            })
            state["workerxy_context_lineage"] = lineage
        return request.override(messages=compacted if applied else request.messages, state=state)

    @staticmethod
    def _standalone_compacted_messages(response: Any, budget: ContextBudget) -> tuple[list[AnyMessage], int]:
        """Convert `/responses/compact` output without decoding opaque items."""
        messages: list[AnyMessage] = []
        opaque_items: list[dict[str, Any]] = []
        for item in list(getattr(response, "output", None) or []):
            raw = (
                item.model_dump(exclude_none=True, mode="json")
                if hasattr(item, "model_dump") else deepcopy(item)
            )
            if not isinstance(raw, dict):
                raise PortableCheckpointValidationError("Native compaction returned an invalid item")
            item_type = str(raw.get("type") or "")
            if item_type == "message":
                role = str(raw.get("role") or "user")
                content = deepcopy(raw.get("content") or [])
                if role == "assistant":
                    messages.append(AIMessage(
                        content=content,
                        response_metadata={
                            "model_provider": "openai",
                            "model_name": budget.api_model_name,
                            "workerxy_provider_compaction": True,
                        },
                    ))
                elif role in {"system", "developer"}:
                    messages.append(SystemMessage(content=content))
                else:
                    messages.append(HumanMessage(content=content))
                continue
            if item_type == "compaction":
                # Preserve every field exactly. LangChain responses/v1 passes
                # this block back as a top-level Responses input item.
                opaque_items.append(deepcopy(raw))
                continue
            raise PortableCheckpointValidationError(
                f"Native compaction returned unsupported item type: {item_type or 'missing'}"
            )
        if not opaque_items:
            raise PortableCheckpointValidationError("Native compaction returned no opaque compaction item")
        messages.append(AIMessage(
            content=opaque_items,
            response_metadata={
                "model_provider": "openai",
                "model_name": budget.api_model_name,
                "workerxy_provider_compaction": True,
            },
        ))
        return messages, len(opaque_items)

    @staticmethod
    def _standalone_payload(request: ModelRequest, budget: ContextBudget) -> tuple[Any, dict[str, Any]]:
        model = request.model
        builder = getattr(model, "_get_request_payload", None)
        if not callable(builder):
            raise ContextArchiveUnavailable("Selected OpenAI adapter cannot construct Responses input")
        input_messages = [
            *([request.system_message] if request.system_message is not None else []),
            *request.messages,
        ]
        payload = builder(input_messages)
        compact_payload = {
            "model": budget.api_model_name,
            "input": payload.get("input"),
        }
        if payload.get("instructions") is not None:
            compact_payload["instructions"] = payload["instructions"]
        if compact_payload["input"] is None:
            raise ContextArchiveUnavailable("Selected OpenAI adapter produced no compactable input")
        return model, compact_payload

    def _commit_provider_generation(
        self, request: ModelRequest, budget: ContextBudget,
        compacted_messages: list[AnyMessage], item_count: int,
    ) -> ModelRequest:
        # Opaque native state is optional; exact evidence references must remain
        # readable even if the provider omits them from its compact response.
        notebook = [deepcopy(message) for message in request.messages
            if isinstance(message, SystemMessage)
            and message.additional_kwargs.get('workerxy_evidence_notebook') is True
            and isinstance(message.content, str) and message.content.startswith(NOTEBOOK_MARKER)]
        compacted_messages = [*compacted_messages, *notebook[-1:]]
        self._journal_event(request, 'provider_compaction_completed', {
            'phase':'native', 'provider':budget.provider, 'model_registry_key':budget.model_registry_key,
            'item_count':item_count, 'outcome':'completed'})
        lineage = (request.state or {}).get("workerxy_context_lineage") or {}
        key = str(lineage.get("conversation_key") or "")
        generation = _ProviderCompactionGeneration(
            provider=budget.provider,
            api_model_name=budget.api_model_name,
            portable_generation=int(lineage.get("base_generation") or 0),
            source_message_count=len(request.messages),
            source_digest=_messages_digest(request.messages),
            compacted_messages=tuple(deepcopy(compacted_messages)),
            item_count=item_count,
        )
        self._remember_provider_generation(key, generation)
        state = dict(request.state or {})
        state["workerxy_provider_context"] = {
            "status": "standalone_compaction_applied",
            "provider": budget.provider,
            "api_model_name": budget.api_model_name,
            "api_mode": "responses_stateless",
            "portable_generation": generation.portable_generation,
            "opaque_item_count": item_count,
        }
        settings = dict(request.model_settings or {})
        settings.pop("context_management", None)
        settings["store"] = False
        return request.override(
            model=self._clone_openai_model(request.model, use_previous_response_id=False),
            messages=compacted_messages, state=state, model_settings=settings,
        )

    def _standalone_compact_sync(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        model, payload = self._standalone_payload(request, budget)
        client = getattr(model, "root_client", None)
        responses = getattr(client, "responses", None)
        if responses is None or not callable(getattr(responses, "compact", None)):
            raise ContextArchiveUnavailable("Selected OpenAI adapter has no standalone compact endpoint")
        self._journal_event(request, 'provider_compaction_requested', {
            'phase':'native', 'provider':budget.provider, 'model_registry_key':budget.model_registry_key,
            'api_mode':'responses_stateless', 'attempt':1})
        response = responses.compact(**payload, timeout=30.0)
        compacted, item_count = self._standalone_compacted_messages(response, budget)
        return self._commit_provider_generation(request, budget, compacted, item_count)

    async def _standalone_compact_async(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        model, payload = self._standalone_payload(request, budget)
        client = getattr(model, "root_async_client", None)
        responses = getattr(client, "responses", None)
        if responses is None or not callable(getattr(responses, "compact", None)):
            raise ContextArchiveUnavailable("Selected OpenAI adapter has no standalone compact endpoint")
        self._journal_event(request, 'provider_compaction_requested', {
            'phase':'native', 'provider':budget.provider, 'model_registry_key':budget.model_registry_key,
            'api_mode':'responses_stateless', 'attempt':1})
        response = await responses.compact(**payload, timeout=30.0)
        compacted, item_count = self._standalone_compacted_messages(response, budget)
        return self._commit_provider_generation(request, budget, compacted, item_count)

    def _calculate_budget(self, request: ModelRequest) -> tuple[ModelRequest, ContextBudget]:
        budget = calculate_context_budget(
            model=request.model,
            messages=request.messages,
            system_message=request.system_message,
            tools=request.tools,
            policy=self.context_policy,
            legacy_max_tokens=self.max_tokens,
        )
        if self.context_policy_enabled:
            try:
                fingerprint, mode = context_usage.profile(request,budget)
                tokens, samples, status = self._usage_feedback.correction(
                    self._conversation_key(request),fingerprint,mode,budget.estimated_input_tokens)
                budget = apply_context_correction(budget,self.context_policy,tokens,samples,status)
            except Exception as exc:
                # Missing feedback cannot turn a completed model call into a retry.
                logger.debug('Context calibration lookup unavailable: %s',type(exc).__name__)
        self.last_budget = budget
        state = dict(request.state or {})
        state["workerxy_context_budget"] = budget.public_dict()
        logger.info(
            "Context budget model=%s provider=%s zone=%s input=%s usable=%s window=%s",
            budget.model_registry_key,
            budget.provider,
            budget.zone,
            budget.estimated_input_tokens,
            budget.usable_input_tokens,
            budget.model_window_tokens,
        )
        return request.override(state=state), budget

    def _require_safe_budget(self, request: ModelRequest) -> ModelRequest:
        """Check the final total input, including protected prompt and tools."""
        if not self.context_policy_enabled:
            return request
        decision = (request.state or {}).get('workerxy_context_budget')
        request, budget = self._calculate_budget(request)
        if not budget.fits:
            raise ContextBudgetExceeded(
                "Selected model request exceeds its safe input budget; reduce context or select a larger model"
            )
        state = {**dict(request.state or {}), 'workerxy_context_final_budget': budget.public_dict()}
        if decision is not None:
            state['workerxy_context_budget'] = decision
        return request.override(state=state)

    def _usage_snapshot(self, request):
        if not self.context_policy_enabled:
            return None
        try:
            budget = (request.state or {}).get('workerxy_context_final_budget')
            if not budget:
                return None
            fingerprint, mode = context_usage.profile(request,SimpleNamespace(**budget))
            return {'sample_id':uuid.uuid4().hex, 'scope_key':self._conversation_key(request),
                'fingerprint':fingerprint,'mode':mode,'base_input':budget['base_estimated_input_tokens'],
                'calibrated_input':budget['estimated_input_tokens'],
                'provider':context_usage.adapter_provider(request.model,budget['provider']),
                'api_name':budget['api_model_name']}
        except Exception as exc:
            logger.debug('Context usage snapshot unavailable: %s',type(exc).__name__)
            return None

    def _observe_usage(self, snapshot, response):
        if snapshot is None:
            return
        try:
            reported, status, source = context_usage.input_usage(response,snapshot['provider'])
            if status == 'matched':
                if snapshot['mode'] != 'plain':
                    status = 'incomparable_context'
                elif not context_usage.response_model_matches(response,snapshot['api_name'],snapshot['provider']):
                    status = 'unmatched_response_model'
                else:
                    message = context_usage._final_message(response)
                    if isinstance(message.content,list) and any(isinstance(block,dict)
                            and block.get('type') == 'compaction' for block in message.content):
                        status = 'incomparable_context'
            sample_id = snapshot['sample_id']
            message = context_usage._final_message(response)
            response_id = getattr(message,'id',None)
            if isinstance(response_id,str) and 0 < len(response_id) <= 256:
                # Hash scoped identifiers to deduplicate copied/replayed responses;
                # provider response IDs are never persisted or exposed.
                sample_id = hashlib.sha256((snapshot['scope_key']+snapshot['fingerprint']+response_id).encode()).hexdigest()
            self._usage_feedback.record(sample_id=sample_id,scope_key=snapshot['scope_key'],
                fingerprint=snapshot['fingerprint'],base_input=snapshot['base_input'],
                calibrated_input=snapshot['calibrated_input'],reported_input=reported,status=status,source=source)
        except Exception as exc:
            logger.debug('Context usage feedback unavailable: %s',type(exc).__name__)

    def _needs_portable_checkpoint(self, request: ModelRequest) -> bool:
        lineage = (request.state or {}).get("workerxy_context_lineage") or {}
        if not lineage.get("checkpoint_applied"):
            return True
        suffix_count = int(lineage.get("suffix_message_count") or 0)
        if suffix_count <= 0:
            return False
        suffix = list(request.messages[-suffix_count:])
        return count_tokens_approximately(suffix) >= self.context_policy.minimum_reclaim_tokens

    @staticmethod
    def _portable_checkpoint_ready(request: ModelRequest) -> bool:
        lineage = (request.state or {}).get("workerxy_context_lineage") or {}
        compaction = (request.state or {}).get("workerxy_context_compaction") or {}
        return bool(lineage.get("checkpoint_applied") or compaction.get("applied"))

    def _native_fallback(
        self, request: ModelRequest, budget: ContextBudget, exc: Exception,
    ) -> ModelRequest:
        self._journal_event(request, 'context_compaction_failed', {
            'phase':'native', 'error_type':type(exc).__name__, 'fallback':'portable_checkpoint'}, key='native_fallback')
        logger.warning(
            "Standalone provider compaction failed; retaining portable checkpoint: %s",
            type(exc).__name__,
        )
        state = dict(request.state or {})
        state["workerxy_provider_context"] = {
            "status": "standalone_compaction_failed",
            "provider": budget.provider,
            "api_model_name": budget.api_model_name,
            "error_type": type(exc).__name__,
            "fallback": "portable_checkpoint",
        }
        return request.override(state=state)

    def _apply_native_sync(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        if not self._native_compaction(budget) or not self._portable_checkpoint_ready(request):
            return request
        if (
            self.context_policy.strategy == "provider_native_preferred"
            and self.context_policy.openai_state_mode == "stateless_compaction"
            and budget.zone == "critical"
        ):
            try:
                return self._standalone_compact_sync(request, budget)
            except Exception as exc:
                return self._native_fallback(request, budget, exc)
        result = self._configure_native_request(request, budget)
        self._journal_event(result, 'context_provider_configured', {'phase':'automatic',
            'provider':budget.provider, 'model_registry_key':budget.model_registry_key})
        return result

    async def _apply_native_async(
        self, request: ModelRequest, budget: ContextBudget,
    ) -> ModelRequest:
        if not self._native_compaction(budget) or not self._portable_checkpoint_ready(request):
            return request
        if (
            self.context_policy.strategy == "provider_native_preferred"
            and self.context_policy.openai_state_mode == "stateless_compaction"
            and budget.zone == "critical"
        ):
            try:
                return await self._standalone_compact_async(request, budget)
            except Exception as exc:
                return self._native_fallback(request, budget, exc)
        result = self._configure_native_request(request, budget)
        self._journal_event(result, 'context_provider_configured', {'phase':'automatic',
            'provider':budget.provider, 'model_registry_key':budget.model_registry_key})
        return result

    def _prepare_model_request(self, request: ModelRequest) -> ModelRequest:
        """Recover portable/provider generations and calculate the effective budget."""
        if not self.context_policy_enabled:
            return request
        request = self._apply_committed_generation(request)
        request, budget = self._calculate_budget(request)
        request = self._drop_incompatible_provider_state(request, budget)
        request = self._apply_provider_generation(request, budget)
        request, _ = self._calculate_budget(request)
        state = dict(request.state or {})
        state["workerxy_action_receipts"] = _extract_action_receipts(request.messages)
        request = request.override(state=state)
        return request

    def _journal_start(self, request, budget, *, portable):
        if self.context_archive is None:
            return request
        native_call = (self._native_compaction(budget) and budget.zone == 'critical'
            and self.context_policy.strategy == 'provider_native_preferred'
            and self.context_policy.openai_state_mode == 'stateless_compaction')
        if not portable and not native_call:
            return request  # Unchanged budget checks/configuration are not new operations.
        operation = self.context_archive.start_operation(self._conversation_key(request),
            context=(request.state or {}).get('workerxy_context_runtime'),
            budget=budget.public_dict(), portable=portable)
        operation['monotonic_start'] = time.monotonic()
        return request.override(state={**dict(request.state or {}),
            '_workerxy_context_operation':operation, 'context_operation_id':operation['operation_id']})

    def _journal_event(self, request, event_type, payload=None, *, key=None):
        operation = (request.state or {}).get('_workerxy_context_operation')
        if operation and self.context_archive is not None:
            self.context_archive.operation_event(operation, event_type, payload, key=key)

    def _journal_finish(self, request, *, error=None):
        state = dict(request.state or {})
        operation = state.pop('_workerxy_context_operation', None)
        if operation and self.context_archive is not None:
            compaction = state.get('workerxy_context_compaction') or {}
            failed = error is not None or bool(compaction and not compaction.get('applied'))
            payload = {'error_type':type(error).__name__} if error else {
                'outcome':'completed' if not failed else 'unchanged', 'reason':compaction.get('reason'),
                'generation':compaction.get('generation'), 'reclaimed_tokens':compaction.get('reclaimed_tokens'),
                'latency_ms':max(0, int((time.monotonic() - operation.get('monotonic_start', time.monotonic())) * 1000))}
            try:
                self.context_archive.finish_operation(operation, failed=failed, payload=payload)
            except context_journal.JournalConflict:
                if error is None:
                    raise
        return request.override(state=state)

    @staticmethod
    def _replayed_tool_result(request: Any) -> ToolMessage | None:
        state = request.state or {}
        lineage = state.get("workerxy_context_lineage") or {}
        if not lineage.get("replay_guard_active"):
            return None
        call = request.tool_call or {}
        name = str(call.get("name") or getattr(request.tool, "name", "") or "")
        arguments = _canonical_tool_arguments(call.get("args") or {})
        for receipt in reversed(state.get("workerxy_action_receipts") or []):
            if (
                isinstance(receipt, dict)
                and receipt.get("tool_name") == name
                and receipt.get("arguments") == arguments
            ):
                logger.warning(
                    "Reused completed action receipt instead of replaying tool=%s", name,
                )
                return ToolMessage(
                    content=str(receipt.get("result") or "Completed without output"),
                    tool_call_id=str(call.get("id") or "workerxy-replayed-action"),
                    name=name or None,
                    additional_kwargs={
                        "workerxy_checkpoint_replay": True,
                        "result_sha256": str(receipt.get("result_sha256") or ""),
                    },
                )
        return None

    def wrap_tool_call(self, request, handler):
        replayed = self._replayed_tool_result(request)
        return replayed if replayed is not None else handler(request)

    async def awrap_tool_call(self, request, handler):
        replayed = self._replayed_tool_result(request)
        return replayed if replayed is not None else await handler(request)

    def wrap_model_call(self, request, handler):
        """Synchronous model call wrapper."""
        request = self._prepare_model_request(request)
        initial_msg_count = len(request.messages)
        delegated = False
        
        def context_edited_handler(req):
            nonlocal delegated
            # Log if pruning happened in ContextEditingMiddleware step
            current_count = len(req.messages)
            if current_count < initial_msg_count:
                logger.info(f"Context pruning active: removed {initial_msg_count - current_count} old messages.")
            
            if self.context_policy_enabled:
                req, budget = self._calculate_budget(req)
                if budget.zone in {"compact", "critical"}:
                    portable = self._needs_portable_checkpoint(req)
                    req = self._journal_start(req, budget, portable=portable)
                    try:
                        if portable:
                            req = self._compact_sync(req, budget)
                        req = self._apply_native_sync(req, budget)
                        req = self._require_safe_budget(req)
                    except Exception as exc:
                        self._journal_finish(req, error=exc)
                        raise
                    req = self._journal_finish(req)
            elif self.summarizer:
                # SummarizationMiddleware implements before_model, not wrap_model_call
                state = {"messages": req.messages}
                updates = self.summarizer.before_model(state, req.runtime)
                if updates and "messages" in updates:
                    logger.info("Context summarization active: condensing older conversation history.")
                    req = req.override(messages=updates["messages"])
            req = self._require_safe_budget(req)
            snapshot = self._usage_snapshot(req)
            delegated = True
            result = handler(req)
            self._observe_usage(snapshot,result)
            return result
            
        try:
            if self.context_policy_enabled:
                # Legacy editing can erase tool output before the archive sees it.
                # Provider-aware compaction preserves evidence transactionally first.
                return context_edited_handler(request)
            return self.context_editor.wrap_model_call(request, context_edited_handler)
        except Exception:
            if not delegated:
                self._require_safe_budget(request)
            raise

    async def awrap_model_call(self, request, handler):
        """Asynchronous model call wrapper."""
        request = self._prepare_model_request(request)
        initial_msg_count = len(request.messages)
        delegated = False
        
        async def context_edited_handler(req):
            nonlocal delegated
            # Log if pruning happened in ContextEditingMiddleware step
            current_count = len(req.messages)
            if current_count < initial_msg_count:
                logger.info(f"Context pruning active: removed {initial_msg_count - current_count} old messages.")
            
            if self.context_policy_enabled:
                req, budget = self._calculate_budget(req)
                if budget.zone in {"compact", "critical"}:
                    portable = self._needs_portable_checkpoint(req)
                    req = self._journal_start(req, budget, portable=portable)
                    try:
                        if portable:
                            req = await self._compact_async(req, budget)
                        req = await self._apply_native_async(req, budget)
                        req = self._require_safe_budget(req)
                    except Exception as exc:
                        self._journal_finish(req, error=exc)
                        raise
                    req = self._journal_finish(req)
            elif self.summarizer:
                # SummarizationMiddleware implements abefore_model, not awrap_model_call
                state = {"messages": req.messages}
                updates = await self.summarizer.abefore_model(state, req.runtime)
                if updates and "messages" in updates:
                    logger.info("Context summarization active: condensing older conversation history.")
                    req = req.override(messages=updates["messages"])
            req = self._require_safe_budget(req)
            snapshot = self._usage_snapshot(req)
            delegated = True
            result = await handler(req)
            self._observe_usage(snapshot,result)
            return result
            
        try:
            if self.context_policy_enabled:
                return await context_edited_handler(request)
            return await self.context_editor.awrap_model_call(request, context_edited_handler)
        except Exception:
            if not delegated:
                self._require_safe_budget(request)
            raise
