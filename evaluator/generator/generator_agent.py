"""
evaluator/generator/generator_agent.py
======================================
LLM Fault Generator Agent.
"""

import json
import logging
from typing import Dict, Any, Optional

from langchain_core.messages import SystemMessage, HumanMessage
from langchain_core.language_models import BaseChatModel

from evaluator.topology.analyzer import CanonicalGraph
from evaluator.generator.scenario_builder import FaultScenario
from evaluator.generator.fault_library_db import FaultLibraryDB

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are an experienced red-team network engineer. 
Given the network topology, design a realistic network fault that the NOC agent must investigate and fix.
Think about what protocols are running, what could plausibly fail, and what symptoms would be observable without revealing the root cause.
Be creative but realistic. You must return your scenario exactly as a JSON object matching the following structure:
{
  "fault_type": "string (e.g. ospf_area_mismatch)",
  "device": "string (name of the device to break)",
  "severity": "string (low, medium, high, critical)",
  "difficulty": "integer (1 to 5)",
  "expected_symptoms": ["string"],
  "expected_root_cause": {"category": "string", "detail": "string"},
  "expected_fix": ["string"],
  "injection_intent": "string (high-level description or suggested CLI commands to break the device)",
  "rollback_intent": "string (high-level description or suggested CLI commands to fix the device)",
  "noc_task_prompt": "string (what to tell the NOC agent, describing only symptoms)"
}
"""

class FaultGeneratorAgent:
    def __init__(self, llm: BaseChatModel, fault_library: FaultLibraryDB):
        self.llm = llm
        self.fault_library = fault_library

    async def generate(self, graph: CanonicalGraph, campaign_id: str, fault_hint: Optional[str] = None, additional_context: Optional[str] = None) -> FaultScenario:
        """
        Generate a fault scenario based on the topology.
        """
        # Serialize graph to text for LLM
        graph_text = f"Topology Source: {graph.source}\nNodes:\n"
        for n in graph.nodes:
            graph_text += f" - {n.name} (Role: {n.role}, Vendor: {n.vendor})\n"
        graph_text += "Links:\n"
        for l in graph.links:
            graph_text += f" - {l.src_node}:{l.src_if} -> {l.dst_node}:{l.dst_if}\n"

        prompt_content = f"Topology:\n{graph_text}\n\n"
        if fault_hint:
            prompt_content += f"The user requested the following fault type or hint: '{fault_hint}'. Please design the scenario around this if possible, while keeping it realistic for the topology.\n\n"
        if additional_context:
            prompt_content += f"Additional Context provided by the user (e.g. server IPs, rules, environment info):\n{additional_context}\n\nPlease take this into account when designing the fault.\n\n"
        prompt_content += "Generate a fault JSON."

        messages = [
            SystemMessage(content=SYSTEM_PROMPT),
            HumanMessage(content=prompt_content)
        ]
        
        logger.info("Calling LLM to generate fault scenario...")
        response = await self.llm.ainvoke(messages)
        content = response.content

        # Normalise content — some LLMs (e.g. Claude) return a list of content blocks
        if isinstance(content, list):
            parts = []
            for block in content:
                if isinstance(block, dict):
                    parts.append(block.get("text", ""))
                else:
                    parts.append(str(block))
            content = "\n".join(parts)

        if not isinstance(content, str):
            content = str(content)

        # Strip markdown fences if present
        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        try:
            scenario_data = json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse LLM output as JSON: {content}")
            raise e

        # Save generated fault type to library
        fault_entry = {
            "fault_type": scenario_data["fault_type"],
            "device_role": next((n.role for n in graph.nodes if n.name == scenario_data["device"]), "unknown"),
            "vendor": next((n.vendor for n in graph.nodes if n.name == scenario_data["device"]), "unknown"),
            "description": f"Generated fault for {scenario_data['fault_type']}",
            "expected_symptoms": scenario_data["expected_symptoms"],
            "expected_root_cause": scenario_data["expected_root_cause"],
            "expected_fix": scenario_data["expected_fix"],
            "inject_commands_template": scenario_data.get("injection_intent", ""),
            "rollback_commands_template": scenario_data.get("rollback_intent", ""),
            "difficulty_hint": str(scenario_data["difficulty"]),
            "source": "llm"
        }
        fault_library_id = await self.fault_library.save_fault(fault_entry)

        # Build ground truth yaml
        ground_truth_yaml = json.dumps(scenario_data, indent=2)

        import uuid
        scenario_id = str(uuid.uuid4())

        scenario = FaultScenario(
            scenario_id=scenario_id,
            fault_id=scenario_data["fault_type"],
            device=scenario_data["device"],
            fault_type=scenario_data["fault_type"],
            severity=scenario_data["severity"],
            difficulty=scenario_data["difficulty"],
            expected_symptoms=scenario_data["expected_symptoms"],
            expected_root_cause=scenario_data["expected_root_cause"],
            expected_fix=scenario_data["expected_fix"],
            ground_truth_yaml=ground_truth_yaml,
            injection_intent=scenario_data.get("injection_intent", ""),
            rollback_intent=scenario_data.get("rollback_intent", ""),
            noc_task_prompt=scenario_data["noc_task_prompt"],
            campaign_id=campaign_id,
            lab_path=graph.lab_path,
            fault_library_id=fault_library_id,
            management_ip=next((n.ip for n in graph.nodes if n.name == scenario_data["device"]), None)
        )

        return scenario
