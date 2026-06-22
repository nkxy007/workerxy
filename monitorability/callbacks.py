from typing import Any, Dict, List, Optional
from langchain_core.callbacks import AsyncCallbackHandler

class MonitorabilityToolTracker(AsyncCallbackHandler):
    """
    Callback handler to track all tool calls executed during an agent run.
    This intercepts tool calls at the LangChain core level, meaning it catches
    both top-level agent tool calls (including subagent delegations) AND
    deeply nested internal tools called by subagents.
    """
    def __init__(self):
        super().__init__()
        self.tool_calls: List[Dict[str, Any]] = []

    async def on_tool_start(
        self,
        serialized: Dict[str, Any],
        input_str: str,
        *,
        run_id: Any,
        parent_run_id: Optional[Any] = None,
        tags: Optional[List[str]] = None,
        metadata: Optional[Dict[str, Any]] = None,
        inputs: Optional[Dict[str, Any]] = None,
        **kwargs: Any,
    ) -> None:
        """Run when tool starts running."""
        name = serialized.get("name", "unknown_tool")
        
        # Determine arguments
        args = inputs if inputs is not None else {}
        
        self.tool_calls.append({
            "name": name,
            "args": args
        })
