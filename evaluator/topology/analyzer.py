"""
evaluator/topology/analyzer.py
==============================
Reads EVE-NG lab topologies or PNG images and converts them to a CanonicalGraph using LLMs.
"""

import yaml
import json
import logging
import base64
from dataclasses import dataclass, field
from typing import List, Optional, Dict, Any
from datetime import datetime, timezone

from langchain_core.messages import SystemMessage, HumanMessage
from langgraph.prebuilt import create_react_agent
from langchain_core.tools import tool
from langchain_core.language_models import BaseChatModel

from net_lab_mcp_server import eveng_export_topology_yaml

logger = logging.getLogger(__name__)

@dataclass
class NodeInfo:
    id: str
    name: str
    ip: Optional[str] = None
    vendor: Optional[str] = None
    os: Optional[str] = None
    role: Optional[str] = None

@dataclass
class LinkInfo:
    src_node: str
    src_if: str
    dst_node: str
    dst_if: str

@dataclass
class CanonicalGraph:
    nodes: List[NodeInfo] = field(default_factory=list)
    links: List[LinkInfo] = field(default_factory=list)
    source: str = 'unknown'
    lab_path: Optional[str] = None
    image_path: Optional[str] = None
    snapshot_time: str = ''


# Wrap the raw MCP function as a LangChain Tool
@tool
async def fetch_eveng_topology_yaml(lab_path: str) -> str:
    """
    Fetches the EVE-NG topology for the given lab path as YAML.
    """
    return await eveng_export_topology_yaml(lab_path)


class TopologyAnalyzer:
    def __init__(self, llm: Optional[BaseChatModel] = None):
        self.llm = llm

    def _parse_llm_json(self, content) -> Dict[str, Any]:
        """Helper to extract and parse JSON from LLM response.

        Handles both plain string responses and list-of-blocks responses
        (e.g. Claude via LangGraph returns content as a list of dicts).
        """
        # Normalise to string — some models return a list of content blocks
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

        if "```json" in content:
            content = content.split("```json")[1].split("```")[0].strip()
        elif "```" in content:
            content = content.split("```")[1].split("```")[0].strip()

        try:
            return json.loads(content)
        except json.JSONDecodeError as e:
            logger.error(f"Failed to parse LLM topology output as JSON: {content}")
            raise e

    def _build_graph_from_dict(self, data: Dict[str, Any], source: str, lab_path: Optional[str] = None, image_path: Optional[str] = None) -> CanonicalGraph:
        graph = CanonicalGraph(
            source=source,
            lab_path=lab_path,
            image_path=image_path,
            snapshot_time=datetime.now(timezone.utc).isoformat()
        )
        
        for n in data.get("nodes", []):
            graph.nodes.append(NodeInfo(
                id=str(n.get("id", "")),
                name=str(n.get("name", "")),
                ip=n.get("ip"),
                vendor=n.get("vendor"),
                os=n.get("os"),
                role=n.get("role")
            ))
            
        for l in data.get("links", []):
            graph.links.append(LinkInfo(
                src_node=str(l.get("src_node", "")),
                src_if=str(l.get("src_if", "")),
                dst_node=str(l.get("dst_node", "")),
                dst_if=str(l.get("dst_if", ""))
            ))
            
        return graph

    async def analyze_from_eveng(self, lab_path: str) -> CanonicalGraph:
        """
        Use a LangGraph agent to fetch the topology and extract structured data.
        """
        logger.info(f"Intelligent analysis of topology from EVE-NG lab: {lab_path}")
        
        if not self.llm:
            raise ValueError("TopologyAnalyzer requires an LLM to analyze EVE-NG labs intelligently.")

        agent = create_react_agent(self.llm, tools=[fetch_eveng_topology_yaml])
        
        prompt = f"""Use your tools to fetch the topology YAML for the lab at path: '{lab_path}'.
Then, act as a network engineer to analyze the topology.
Infer the vendor (e.g. cisco_ios, cisco_nxos, juniper_junos, arista_eos, linux) and role (e.g. router, switch, firewall, server, client) for each device based on its name and image template.
Identify all links.
Return ONLY a valid JSON object matching this schema:
{{
  "nodes": [
    {{"id": "1", "name": "R1", "vendor": "cisco_ios", "os": "vios", "role": "router"}}
  ],
  "links": [
    {{"src_node": "R1", "src_if": "e0/0", "dst_node": "R2", "dst_if": "e0/1"}}
  ]
}}
IMPORTANT: For links, use the node names (not IDs) for src_node and dst_node.
"""
        
        response = await agent.ainvoke({"messages": [HumanMessage(content=prompt)]})

        # The final message is NOT always the last one — on some models the last
        # message can be a ToolMessage.  Walk backwards to find the last AIMessage.
        final_message_content = None
        for msg in reversed(response["messages"]):
            if hasattr(msg, "type") and msg.type == "ai":
                final_message_content = msg.content
                break
            # Fallback: any object that is not a ToolMessage
            if not hasattr(msg, "tool_call_id"):
                final_message_content = msg.content
                break

        if not final_message_content:
            msg_types = [type(m).__name__ for m in response["messages"]]
            logger.error(f"No usable AI message found. Message types: {msg_types}")
            raise ValueError("LangGraph topology agent returned no usable AI message.")

        logger.debug(f"Topology LLM final content (first 500 chars): {str(final_message_content)[:500]}")
        data = self._parse_llm_json(final_message_content)
        return self._build_graph_from_dict(data, source='eveng', lab_path=lab_path)

    async def analyze_from_image(self, image_path: str) -> CanonicalGraph:
        """
        Use a Vision LLM to extract topology from a PNG image.
        """
        logger.info(f"Intelligent analysis of topology from image: {image_path}")
        
        if not self.llm:
            raise ValueError("TopologyAnalyzer requires a Vision-capable LLM to analyze images.")
            
        with open(image_path, "rb") as image_file:
            encoded_string = base64.b64encode(image_file.read()).decode('utf-8')
            
        prompt = """You are an expert network architect. Look at this network diagram and extract the topology.
Identify all devices, infer their vendors and roles (router, switch, firewall) based on standard iconography.
List all physical links between them.
Return ONLY a valid JSON object matching this schema:
{
  "nodes": [
    {"id": "1", "name": "R1", "vendor": "cisco_ios", "os": "unknown", "role": "router"}
  ],
  "links": [
    {"src_node": "R1", "src_if": "e0/0", "dst_node": "R2", "dst_if": "e0/1"}
  ]
}
"""
        
        messages = [
            HumanMessage(
                content=[
                    {"type": "text", "text": prompt},
                    {
                        "type": "image_url",
                        "image_url": {
                            "url": f"data:image/png;base64,{encoded_string}"
                        }
                    }
                ]
            )
        ]
        
        response = await self.llm.ainvoke(messages)
        content = response.content
        
        data = self._parse_llm_json(content)
        return self._build_graph_from_dict(data, source='image', image_path=image_path)
