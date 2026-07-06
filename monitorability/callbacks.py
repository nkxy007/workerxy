import time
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
        self._active_tools: Dict[Any, int] = {}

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
        
        index = len(self.tool_calls)
        self.tool_calls.append({
            "name": name,
            "args": args,
            "start_time": time.time(),
            "status": "running"
        })
        self._active_tools[run_id] = index

    async def on_tool_end(
        self,
        output: Any,
        *,
        run_id: Any,
        parent_run_id: Optional[Any] = None,
        **kwargs: Any,
    ) -> None:
        """Run when tool ends running."""
        if run_id in self._active_tools:
            index = self._active_tools[run_id]
            tool_call = self.tool_calls[index]
            end_time = time.time()
            tool_call["end_time"] = end_time
            tool_call["latency_seconds"] = end_time - tool_call["start_time"]
            tool_call["status"] = "success"
            del self._active_tools[run_id]

    async def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: Any,
        parent_run_id: Optional[Any] = None,
        **kwargs: Any,
    ) -> None:
        """Run when tool errors."""
        if run_id in self._active_tools:
            index = self._active_tools[run_id]
            tool_call = self.tool_calls[index]
            end_time = time.time()
            tool_call["end_time"] = end_time
            tool_call["latency_seconds"] = end_time - tool_call["start_time"]
            tool_call["status"] = "error"
            tool_call["error"] = str(error)
            del self._active_tools[run_id]
