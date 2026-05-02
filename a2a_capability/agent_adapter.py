"""
A2A Agent Adapter — bridges A2A protocol messages to WrappedAgent invocations.

Keeps the A2A server decoupled from LangChain/LangGraph internals.
"""

import logging
from typing import Any, Dict, List, AsyncIterator, Optional

from langchain_core.messages import HumanMessage, AIMessage, ToolMessage

logger = logging.getLogger("a2a_agent_adapter")


class A2AAgentAdapter:
    """Bridges A2A protocol messages to WrappedAgent invocations."""

    def __init__(self, wrapped_agent: Any):
        self.agent = wrapped_agent

    async def process_message(self, content: str, history: Optional[List[Dict[str, Any]]] = None) -> str:
        """
        Synchronous (blocking) invocation — returns final text response.
        
        Args:
            content: The user message text.
            history: Optional prior message history as LangChain-compatible dicts.
            
        Returns:
            The final AI response text.
        """
        messages = self._build_messages(content, history)

        logger.info(f"A2A adapter invoking agent with {len(messages)} messages")
        result = await self.agent.ainvoke({"messages": messages})
        return self._extract_final_response(result)

    async def process_message_streaming(
        self, content: str, history: Optional[List[Dict[str, Any]]] = None
    ) -> AsyncIterator[Dict[str, Any]]:
        """
        Streaming invocation — yields status and content chunks.
        
        Yields dicts with:
            {"type": "status", "state": "TASK_STATE_WORKING"}
            {"type": "text_chunk", "content": "partial text..."}  
            {"type": "tool_call", "name": "...", "args": {...}}
            {"type": "final_response", "content": "full text"}
        """
        messages = self._build_messages(content, history)

        logger.info(f"A2A adapter streaming agent with {len(messages)} messages")

        last_message_count = len(messages)

        async for chunk in self.agent.astream(
            {"messages": messages},
            stream_mode="values",
        ):
            if "messages" not in chunk:
                continue

            all_messages = chunk["messages"]
            if len(all_messages) <= last_message_count:
                continue

            new_msgs = all_messages[last_message_count:]
            for msg in new_msgs:
                if isinstance(msg, AIMessage):
                    if hasattr(msg, "tool_calls") and msg.tool_calls:
                        for tool_call in msg.tool_calls:
                            yield {
                                "type": "tool_call",
                                "name": tool_call["name"],
                                "args": tool_call.get("args", {}),
                            }
                    if msg.content:
                        yield {
                            "type": "text_chunk",
                            "content": msg.content,
                        }
                elif isinstance(msg, ToolMessage):
                    yield {
                        "type": "tool_result",
                        "name": getattr(msg, "name", "unknown"),
                    }

            last_message_count = len(all_messages)
            messages = list(all_messages)

        # Yield the final complete response
        final_text = self._extract_final_response({"messages": messages})
        if final_text:
            yield {"type": "final_response", "content": final_text}

    def _build_messages(
        self, content: str, history: Optional[List[Dict[str, Any]]] = None
    ) -> list:
        """Build LangChain message list from A2A content and optional history."""
        messages = []

        if history:
            for msg in history:
                role = msg.get("role", "ROLE_USER")
                parts = msg.get("parts", [])
                text = ""
                for part in parts:
                    if "text" in part:
                        text += part["text"]
                    elif "content" in part:
                        text += part["content"]

                if role in ("ROLE_USER", "user"):
                    messages.append(HumanMessage(content=text))
                elif role in ("ROLE_AGENT", "agent"):
                    messages.append(AIMessage(content=text))

        # Add the current message
        messages.append(HumanMessage(content=content))
        return messages

    def _extract_final_response(self, result: Any) -> str:
        """Extract the final AI text from an agent result."""
        if isinstance(result, dict) and "messages" in result:
            # Walk backward to find last non-tool-call AIMessage
            for msg in reversed(result["messages"]):
                if isinstance(msg, AIMessage) and msg.content and not getattr(msg, "tool_calls", None):
                    return msg.content
            # Fallback: any AIMessage with content
            for msg in reversed(result["messages"]):
                if isinstance(msg, AIMessage) and msg.content:
                    return msg.content
        elif isinstance(result, str):
            return result
        
        return "No response generated."

    def get_skills_info(self) -> List[Dict[str, Any]]:
        """
        Gather skills from SKILL.md files and registered A2A subagents.
        
        Returns a list of A2A AgentSkill-compatible dicts.
        """
        skills = []

        # 1. SKILL.md files from SkillsMiddleware
        for middleware in getattr(self.agent, "middlewares", []):
            if hasattr(middleware, "scan_skills"):
                try:
                    scanned = middleware.scan_skills()
                    for skill in scanned:
                        skills.append({
                            "id": skill.get("name", "unknown").lower().replace(" ", "-"),
                            "name": skill.get("name", "Unknown Skill"),
                            "description": skill.get("description", "No description"),
                            "tags": ["local-skill", "procedure"],
                            "inputModes": ["text/plain"],
                            "outputModes": ["text/plain"],
                        })
                except Exception as e:
                    logger.warning(f"Failed to scan skills: {e}")

        # 2. Registered A2A subagents
        a2a_mw = getattr(self.agent, "a2a_middleware", None)
        if a2a_mw and hasattr(a2a_mw, "remote_agents"):
            for name, client in a2a_mw.remote_agents.items():
                card = getattr(client, "agent_card", None)
                if not card:
                    continue
                capabilities = card.get("capabilities", [])
                if isinstance(capabilities, list):
                    cap_tags = [c.lower().replace(" ", "-") for c in capabilities]
                else:
                    cap_tags = []
                skills.append({
                    "id": f"subagent-{name.lower().replace(' ', '-')}",
                    "name": card.get("name", name),
                    "description": f"Delegate to {card.get('name', name)}: {card.get('description', 'Specialized subagent')}",
                    "tags": ["subagent", "delegation"] + cap_tags,
                    "inputModes": ["text/plain"],
                    "outputModes": ["text/plain"],
                })

        return skills
