"""
WorkerXY TUI — Task Manager Service
Handles async spawning, tracking, and cancellation of agent executions.
"""
import asyncio
import json
import uuid
import datetime
import hashlib
from pathlib import Path
from typing import Dict, List, Any

from langchain_core.messages import HumanMessage, AIMessage, message_to_dict, messages_from_dict

from net_deepagent_cli.config import AgentConfig
from net_deepagent_cli.tui.events.event_types import (
    TaskStarted, TaskCompleted, TaskFailed, TaskCancelled, TaskStageChanged,
    AgentStarted, AgentFinished, AgentFailed, AssistantMessageReceived
)
from net_deepagent_cli.tui.services.ui_state import normalize_content
from services.event_bus import get_event_bus
from services.trace_listener import get_trace_listener
from services.trace_db import get_trace_db
from utils.session_archiver import fire_and_forget_archive


class TaskManager:
    """Manages the background execution of tasks in the TUI and session context history."""
    
    def __init__(self):
        self._tasks: Dict[str, asyncio.Task] = {}
        self._bus = get_event_bus()
        self.messages: List[Any] = []
        # Start persistent trace listener to record execution graph telemetry to SQLite DB
        self._trace_listener = get_trace_listener()
        self._trace_listener.start()

    async def load_task_trace(self, task_id: str) -> Dict[str, Any]:
        """Fetch persistent trace and spans from TraceDB by task_id."""
        db = get_trace_db()
        return await db.get_trace(task_id)

    async def list_saved_traces(self, limit: int = 50) -> List[Dict[str, Any]]:
        """List historical persistent traces from TraceDB."""
        db = get_trace_db()
        return await db.list_traces(limit=limit)


    def new_session(self) -> None:
        """Clear current conversation history for a new session."""
        self.messages.clear()

    def save_session(self, session_name: str, agent_name: str = "net_agent") -> Path:
        """Save current message context to a session JSON file."""
        config_manager = AgentConfig(agent_name)
        sessions_dir = config_manager.sessions_dir
        sessions_dir.mkdir(parents=True, exist_ok=True)

        filename = session_name if session_name.endswith(".json") else f"{session_name}.json"
        filepath = sessions_dir / filename

        serialized = [message_to_dict(m) for m in self.messages]
        with open(filepath, 'w') as f:
            json.dump(serialized, f, indent=2)

        # Fire and forget ChromaDB archive
        try:
            fire_and_forget_archive(self.messages, session_name)
        except Exception:
            pass

        return filepath

    def load_session(self, session_name: str, agent_name: str = "net_agent") -> List[Any]:
        """Load a saved session JSON file into current message context."""
        config_manager = AgentConfig(agent_name)
        sessions_dir = config_manager.sessions_dir

        if choice := session_name:
            if not choice.endswith(".json"):
                filepath = sessions_dir / f"{choice}.json"
            else:
                filepath = sessions_dir / choice
        else:
            raise ValueError("Session name is required.")

        if not filepath.exists():
            raise FileNotFoundError(f"Session file '{filepath.name}' not found.")

        with open(filepath, 'r') as f:
            data = json.load(f)

        restored_messages = messages_from_dict(data)
        self.messages.clear()
        self.messages.extend(restored_messages)
        return self.messages

    def list_sessions(self, agent_name: str = "net_agent") -> List[Dict[str, Any]]:
        """Return metadata list of available saved sessions."""
        config_manager = AgentConfig(agent_name)
        sessions_dir = config_manager.sessions_dir
        if not sessions_dir.exists():
            return []

        available = list(sessions_dir.glob("*.json"))
        results = []
        for p in sorted(available, key=lambda x: x.stat().st_mtime, reverse=True):
            try:
                mtime = datetime.datetime.fromtimestamp(p.stat().st_mtime).strftime("%Y-%m-%d %H:%M")
                size_kb = f"{p.stat().st_size / 1024:.1f} KB"
                with open(p, 'r') as f:
                    count = len(json.load(f))
                results.append({
                    "name": p.stem,
                    "filename": p.name,
                    "count": count,
                    "mtime": mtime,
                    "size": size_kb,
                })
            except Exception:
                results.append({"name": p.stem, "filename": p.name, "count": 0, "mtime": "???", "size": "???"})
        return results

    async def submit_task(self, agent, user_input: str, task_name: str = "User Request", source: str = "deep_agent") -> str:
        """
        Submits a new async task and tracks its lifecycle.
        Returns the generated task_id.
        """
        task_id = f"task-{uuid.uuid4().hex[:8]}"
        
        if task_name == "User Request" and user_input:
            clean_input = " ".join(user_input.split())
            task_name = clean_input[:35] + ("..." if len(clean_input) > 35 else "")

        # Fire off the execution as a background asyncio.Task
        loop = asyncio.get_running_loop()
        background_task = loop.create_task(
            self._execute_agent_run(agent, user_input, task_id, task_name, source)
        )
        self._tasks[task_id] = background_task
        
        # Remove from tracking when done
        background_task.add_done_callback(lambda t: self._tasks.pop(task_id, None))
        
        return task_id

    async def cancel_task(self, task_id: str) -> bool:
        """Attempts to cancel a running task."""
        task = self._tasks.get(task_id)
        if task and not task.done():
            task.cancel()
            await self._bus.publish(TaskCancelled(task_id=task_id))
            return True
        return False

    async def _execute_agent_run(self, agent, user_input: str, task_id: str, task_name: str, source: str) -> None:
        """The actual async coroutine that runs the agent and emits telemetry."""
        # Broadcast that the high-level task has started
        await self._bus.publish(TaskStarted(
            task_id=task_id,
            task_name=task_name,
            source=source,
            user_input=user_input,
        ))

        try:
            self.messages.append(HumanMessage(content=user_input))
            
            output = ""
            total_tokens = 0
            
            # Keep track of nodes we actually emitted to the UI
            accepted_node_ids = set()
            
            def is_relevant(kind: str, name: str) -> bool:
                if "tool" in kind or "chat_model" in kind:
                    return True
                if name == "LangGraph":
                    return True
                name_lower = name.lower()
                if any(x in name_lower for x in ["middleware", "before_", "after_", "log_", "announce_"]):
                    return False
                if name_lower == "model":
                    return False
                return True
            
            async for event in agent.astream_events(
                {"messages": self.messages},
                config={"recursion_limit": 250, 'metadata':{'workerxy_context':{
                    'trace_id':task_id, 'turn_id':task_id, 'session_id':source or 'tui_session',
                    'owner_hash':hashlib.sha256(b'').hexdigest()}}},
                version="v2",
            ):
                kind = event["event"]
                run_id = event["run_id"]
                name = event["name"]
                
                # Check if we should render this node
                if not is_relevant(kind, name):
                    continue
                
                # If we are starting it, mark it accepted
                if kind.endswith("_start"):
                    accepted_node_ids.add(run_id)
                elif run_id not in accepted_node_ids:
                    # If we didn't accept the start, don't emit the end/error
                    continue
                
                # Find the closest valid parent by walking up the ancestry chain
                parent_ids = event.get("parent_ids", [])
                ui_parent_id = None
                for pid in reversed(parent_ids):
                    if pid in accepted_node_ids:
                        ui_parent_id = pid
                        break
                
                if kind in ("on_chain_start", "on_tool_start", "on_chat_model_start"):
                    node_kind = "tool_call" if kind == "on_tool_start" else "agent_call"
                    # Only the absolute root gets the task_id link
                    node_task_id = task_id if ui_parent_id is None else None
                    
                    # Extract metadata for Inspector
                    metadata = event.get("metadata", {})
                    data = event.get("data", {})
                    data_meta = data.get("metadata", {}) if isinstance(data, dict) else {}
                    inv_params = data.get("invocation_params", {}) if isinstance(data, dict) else {}

                    model_name = (
                        data_meta.get("ls_model_name")
                        or inv_params.get("model_name")
                        or inv_params.get("model")
                        or (name if kind == "on_chat_model_start" else None)
                    )

                    agent_type = (
                        metadata.get("langgraph_node")
                        or metadata.get("agent_type")
                        or (name if kind == "on_chain_start" else None)
                    )

                    raw_input_str = None
                    if isinstance(data, dict) and "input" in data:
                        raw_inp = data["input"]
                        raw_input_str = str(raw_inp)

                    # Update live task stage
                    if kind == "on_chat_model_start":
                        await self._bus.publish(TaskStageChanged(task_id=task_id, stage="Thinking (LLM)"))
                    elif kind == "on_tool_start":
                        await self._bus.publish(TaskStageChanged(task_id=task_id, stage=f"Tool: {name}"))
                    
                    await self._bus.publish(AgentStarted(
                        node_id=run_id,
                        label=name,
                        parent_id=ui_parent_id,
                        task_id=node_task_id,
                        kind=node_kind,
                        model=model_name,
                        agent_type=agent_type,
                        raw_input=raw_input_str,
                    ))
                    
                elif kind in ("on_chain_end", "on_tool_end", "on_chat_model_end"):
                    data = event.get("data", {})
                    out = data.get("output", "")
                    
                    prompt_tokens = 0
                    comp_tokens = 0
                    
                    # RouterAwareLLM proxies the concrete provider call and
                    # receives the same response usage in LangChain callbacks.
                    # Count only the concrete provider event.
                    if (
                        kind == "on_chat_model_end"
                        and str(name).lower().replace("-", "") != "routerawarellm"
                    ):
                        # Attempt to extract token usage from LLM response
                        # 1. Try modern usage_metadata (LangChain 0.2+)
                        if hasattr(out, "usage_metadata") and isinstance(out.usage_metadata, dict):
                            usage = out.usage_metadata
                            prompt_tokens = usage.get("input_tokens", 0)
                            comp_tokens = usage.get("output_tokens", 0)
                            total_tokens += usage.get("total_tokens", 0)
                        # 2. Fallback to response_metadata['token_usage'] (older or certain models)
                        elif hasattr(out, "response_metadata") and isinstance(out.response_metadata, dict):
                            usage = out.response_metadata.get("token_usage", {})
                            prompt_tokens = usage.get("prompt_tokens", 0)
                            comp_tokens = usage.get("completion_tokens", 0)
                            total_tokens += usage.get("total_tokens", 0)
                            
                    elif kind == "on_chain_end" and ui_parent_id is None:
                        # Extract final output from root chain
                        if isinstance(out, dict) and "messages" in out:
                            self.messages = list(out["messages"])
                            last = self.messages[-1]
                            output = normalize_content(getattr(last, "content", str(last)))
                        else:
                            output = normalize_content(out)
                            self.messages.append(AIMessage(content=output))
                            
                    raw_output_str = str(out) if out is not None else None

                    await self._bus.publish(AgentFinished(
                        node_id=run_id,
                        prompt_tokens=prompt_tokens,
                        completion_tokens=comp_tokens,
                        raw_output=raw_output_str,
                    ))
                    
                elif kind in ("on_chain_error", "on_tool_error", "on_chat_model_error"):
                    error_msg = str(event.get("data", {}).get("error", "Unknown error"))
                    await self._bus.publish(AgentFailed(
                        node_id=run_id,
                        error=error_msg
                    ))

            # The full stream finished
            await self._bus.publish(TaskStageChanged(task_id=task_id, stage="Completed"))
            await self._bus.publish(AssistantMessageReceived(content=output))
            await self._bus.publish(TaskCompleted(
                task_id=task_id, 
                total_tokens=total_tokens,
                estimated_cost=0.0,
                final_output=output,
            ))
            
        except asyncio.CancelledError:
            await self._bus.publish(TaskCancelled(task_id=task_id))
            raise
        except Exception as e:
            # We don't have a definitive root_node_id here if it failed outside the stream,
            # but we still mark the task as failed.
            await self._bus.publish(TaskFailed(task_id=task_id, error=str(e)))
