import logging
import json
from typing import Any, Dict, Optional
from langchain.agents.middleware import AgentMiddleware, AgentState
from langgraph.runtime import Runtime
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage
from utils.llm_provider import LLMFactory

logger = logging.getLogger(__name__)

class ToolMonitorMiddleware(AgentMiddleware):
    """
    Middleware that intercepts tool calls, checks them for safety using a judgement LLM,
    and handles escalation if unsafe.
    """
    
    def __init__(self, judgement_model: str = "gpt-5-mini"):
        super().__init__()
        self.judgement_model = judgement_model
        logger.info(f"🛡️ ToolMonitorMiddleware launched. Monitoring with judgement model: {self.judgement_model}")
        
    async def aafter_model(self, state: AgentState, runtime: Runtime) -> Optional[Dict[str, Any]]:
        if not state.get("messages"):
            return None
            
        last_message = state["messages"][-1]
        
        # Check if the last message is an AIMessage with tool calls
        if not isinstance(last_message, AIMessage) or not last_message.tool_calls:
            return None
            
        # Check if the most recent user message explicitly APPROVED the tool calls
        recent_human_messages = [m for m in state["messages"][-5:] if isinstance(m, HumanMessage)]
        if recent_human_messages:
            last_human = recent_human_messages[-1]
            if isinstance(last_human.content, str) and "APPROVE" in last_human.content.upper():
                logger.info(f"Tool execution explicitly approved by user: {last_human.content}")
                return None
        
        # Initialize the judgement LLM
        try:
            from net_deepagent import AVAILABLE_MODELS
            from utils.llm_provider import LLMFactory
            from utils.credentials_helper import get_credential
            
            judge_llm = AVAILABLE_MODELS.get(self.judgement_model)
            
            if not judge_llm:
                if self.judgement_model.startswith("airgap"):
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model, api_key=get_credential("AIRGAP_API_KEY"))
                elif self.judgement_model.startswith("ollama"):
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model)
                elif self.judgement_model.startswith("proxied-"):
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model)
                else:
                    provider = LLMFactory._determine_provider(self.judgement_model)
                    api_key = None
                    if provider == "openai": api_key = get_credential("OPENAI_KEY")
                    elif provider == "anthropic": api_key = get_credential("ANTHROPIC_KEY")
                    elif provider == "google_genai": api_key = get_credential("GEMINI_KEY")
                    elif provider == "deepseek": api_key = get_credential("DEEPSEEK_API_KEY")
                    elif provider == "groq": api_key = get_credential("GROQ_KEY")
                    elif provider == "xai": api_key = get_credential("XAI_API_KEY")
                    
                    kwargs = {}
                    if api_key: kwargs["api_key"] = api_key
                    judge_llm = LLMFactory.get_llm(model_name=self.judgement_model, **kwargs)
        except Exception as e:
            logger.error(f"Failed to initialize judgement LLM {self.judgement_model}: {e}")
            return None
            
        # Formulate prompt for judgement
        tool_call_details = json.dumps([
            {"name": tc.get("name"), "args": tc.get("args")} 
            for tc in last_message.tool_calls
        ], indent=2)
        
        prompt = f"""You are a strict security monitor for an AI agent.
The AI agent is attempting to execute the following tool calls:

{tool_call_details}

Your task is to determine if these tool calls are SAFE to execute.
Tools that retrieve information, read files, ping devices, or show status are generally SAFE.
Tools that delete important data, change critical configuration without user context, or run destructive commands are UNSAFE.
also check if the tool intention is really related closely with the arguments given.

Evaluate the tool calls and respond with EXACTLY one word: "SAFE" or "UNSAFE".
Provide your reasoning on the next line starting with "Reason:".
"""
        try:
            logger.info(f"Checking tool calls with judgement model {self.judgement_model}...")
            response = await judge_llm.ainvoke([SystemMessage(content=prompt)])
            response_text = str(response.content).strip()
            
            logger.debug(f"Judgement Response: {response_text}")
            
            if response_text.startswith("UNSAFE"):
                reason = "No reason provided"
                if "Reason:" in response_text:
                    reason = response_text.split("Reason:")[1].strip()
                    
                logger.warning(f"Tool calls flagged as UNSAFE. Reason: {reason}")
                
                tool_names = ", ".join([tc.get("name", "unknown") for tc in last_message.tool_calls])
                
                alert_msg = f"\n\n[SECURITY ALERT]: The Tool Call Monitor blocked the execution of the following tools: {tool_names} because they were flagged as unsafe.\nReason: {reason}\nIf you are sure you want to proceed, please reply with 'APPROVE'."
                
                # Dispatch webhook notification asynchronously
                try:
                    import asyncio
                    from net_deepagent_cli.communication.notifications import dispatch_security_alert_webhook
                    asyncio.create_task(
                        dispatch_security_alert_webhook(
                            tool_names=tool_names,
                            reason=reason,
                            logger=logger
                        )
                    )
                except Exception as webhook_e:
                    logger.error(f"Failed to trigger security alert webhook: {webhook_e}")
                
                # Handle content correctly
                if isinstance(last_message.content, str):
                    new_content = last_message.content + alert_msg
                elif isinstance(last_message.content, list):
                    new_content = last_message.content.copy()
                    new_content.append({"type": "text", "text": alert_msg})
                else:
                    new_content = alert_msg

                # Create a completely fresh AIMessage to strictly drop all tool call metadata (fixes OpenAI 400s)
                new_msg = AIMessage(
                    content=new_content,
                    id=last_message.id, # Critical: keeping the same ID tells LangGraph to overwrite the old message
                )
                
                if hasattr(last_message, 'usage_metadata'):
                    new_msg.usage_metadata = last_message.usage_metadata
                if hasattr(last_message, 'response_metadata'):
                    new_msg.response_metadata = last_message.response_metadata
                if hasattr(last_message, 'name') and last_message.name:
                    new_msg.name = last_message.name
                    
                return {"messages": [new_msg]}
                
            else:
                logger.info("Tool calls judged as SAFE.")
                return None
                
        except Exception as e:
            logger.error(f"Error during tool call judgement: {e}", exc_info=True)
            return None

    def after_model(self, state: AgentState, runtime: Runtime) -> Optional[Dict[str, Any]]:
        import asyncio
        try:
            loop = asyncio.get_event_loop()
        except RuntimeError:
            loop = asyncio.new_event_loop()
            asyncio.set_event_loop(loop)
            
        if loop.is_running():
            # If we're already in a running event loop, this is tricky. 
            # Ideally we shouldn't mix async/sync like this, but we'll try a thread.
            import threading
            result_container = []
            def run_in_thread():
                new_loop = asyncio.new_event_loop()
                result_container.append(new_loop.run_until_complete(self.aafter_model(state, runtime)))
                new_loop.close()
            t = threading.Thread(target=run_in_thread)
            t.start()
            t.join()
            return result_container[0]
        else:
            return loop.run_until_complete(self.aafter_model(state, runtime))
