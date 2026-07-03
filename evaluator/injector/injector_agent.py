import logging
from typing import Dict, List, Tuple
from langchain_core.tools import tool
from langgraph.prebuilt import create_react_agent
from langchain_core.messages import HumanMessage, SystemMessage
from evaluator.generator.scenario_builder import FaultScenario
from net_lab_mcp_server import eveng_send_commands

logger = logging.getLogger(__name__)

class FaultInjectorAgent:
    def __init__(self, agent_service, llm=None):
        self.agent_service = agent_service
        # Use the explicitly supplied LLM if provided, otherwise fall back to
        # the agent_service default.  This lets the campaign runner honour the
        # model chosen by the user in the UI.
        if llm is not None:
            self.llm = llm
        else:
            self.llm = self.agent_service.get_llm_for_model(
                self.agent_service.get_default_models()['main_model']
            )

        @tool
        async def send_device_commands(lab_path: str, node_name: str, commands: List[str]) -> str:
            """
            Send a list of commands to a network device via its console.
            Returns the transcript of the session, including outputs and any errors.
            """
            return await eveng_send_commands(lab_path=lab_path, node_name=node_name, commands=commands)

        self.tools = [send_device_commands]
        self.agent = create_react_agent(self.llm, self.tools)

    async def execute(self, scenario: FaultScenario) -> Tuple[bool, str, List[str]]:
        """
        Inject the fault defined in the scenario.
        Returns: (success_boolean, transcript, list_of_commands_used)
        """
        system_prompt = f"""You are an expert Red-Team Network Automation Agent.
Your task is to inject a fault into a network device to test the NOC's ability to fix it.
Topology Device Target: {scenario.device}
Fault Intent: {scenario.injection_intent}
Lab Path: {scenario.lab_path}

Instructions:
1. Use the `send_device_commands` tool to connect to the device console and issue commands to implement the fault intent.
2. Read the output from your commands. If there's a syntax error, try to figure out the correct command and try again.
3. Once you have successfully implemented the intent, verify it is active.
4. When you are finished, you MUST return a final response containing the exact list of commands you used to successfully inject the fault, formatted as a JSON array inside a markdown block:
```json
[
  "command 1",
  "command 2"
]
```
If you absolutely cannot inject the fault after trying, return your failure reason without the JSON array.
"""
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content="Please begin the fault injection process.")
        ]
        
        logger.info(f"FaultInjectorAgent starting injection for {scenario.device}")
        
        try:
            result = await self.agent.ainvoke({"messages": messages})
            final_message_content = result["messages"][-1].content
            
            # Normalise content in case it's a list of blocks (e.g. Claude)
            if isinstance(final_message_content, list):
                parts = []
                for block in final_message_content:
                    if isinstance(block, dict):
                        parts.append(block.get("text", ""))
                    else:
                        parts.append(str(block))
                final_message_str = "\n".join(parts)
            else:
                final_message_str = str(final_message_content)
            
            # Extract JSON commands from final message
            commands_used = []
            if "```json" in final_message_str:
                import json
                try:
                    json_str = final_message_str.split("```json")[1].split("```")[0].strip()
                    commands_used = json.loads(json_str)
                except Exception as e:
                    logger.error(f"Failed to parse commands JSON from agent: {e}")
            
            success = len(commands_used) > 0
            
            # Compile a transcript from the tool calls
            transcript = ""
            for m in result["messages"]:
                if m.type == "tool":
                    transcript += f"\n[Output from device:]\n{m.content}\n"
                elif m.type == "ai" and m.content:
                    transcript += f"\n[Agent Thought:]\n{m.content}\n"

            if not transcript:
                transcript = final_message_str

            return success, transcript, commands_used
            
        except Exception as e:
            logger.error(f"FaultInjectorAgent encountered an error: {e}")
            return False, str(e), []

    async def rollback(self, scenario: FaultScenario) -> Tuple[bool, str]:
        """
        Rollback the fault defined in scenario using its rollback_intent and
        the injection_commands that were recorded during execute().
        Returns: (success_boolean, transcript)
        """
        rollback_hint = scenario.rollback_intent or ""
        injection_cmds = scenario.injection_commands or []
        cmd_summary = "\n".join(f"  - {c}" for c in injection_cmds) if injection_cmds else "  (unknown)"

        system_prompt = f"""You are an expert Network Automation Agent performing fault rollback.
Your task is to UNDO a previously injected network fault on a device.
Topology Device Target: {scenario.device}
Lab Path: {scenario.lab_path}
Rollback Intent: {rollback_hint}
Original Injection Commands (for context):
{cmd_summary}

Instructions:
1. Use the `send_device_commands` tool to connect to the device and issue the necessary undo/no-form commands.
2. Verify the fault has been removed.
3. Return a brief summary of what you did.
"""
        messages = [
            SystemMessage(content=system_prompt),
            HumanMessage(content="Please begin the rollback process.")
        ]

        logger.info(f"FaultInjectorAgent starting rollback for {scenario.device}")

        try:
            result = await self.agent.ainvoke({"messages": messages})
            transcript = ""
            for m in result["messages"]:
                if m.type == "tool":
                    transcript += f"\n[Output from device:]\n{m.content}\n"
                elif m.type == "ai" and m.content:
                    transcript += f"\n[Agent Thought:]\n{m.content}\n"
            if not transcript:
                transcript = str(result["messages"][-1].content)
            success = "error" not in transcript.lower() and "invalid input" not in transcript.lower()
            return success, transcript
        except Exception as e:
            logger.error(f"FaultInjectorAgent rollback error: {e}")
            return False, str(e)
