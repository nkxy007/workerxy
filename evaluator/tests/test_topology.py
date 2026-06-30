import pytest
import json
from unittest.mock import patch, AsyncMock, MagicMock
from evaluator.topology.analyzer import TopologyAnalyzer, CanonicalGraph, NodeInfo, LinkInfo
from evaluator.topology.graph_builder import TopologyGraphBuilder
from langchain_core.messages import AIMessage

@pytest.fixture
def mock_llm_json():
    return json.dumps({
        "nodes": [
            {"id": "1", "name": "R1", "vendor": "cisco_ios", "os": "vios", "role": "router"},
            {"id": "2", "name": "R2", "vendor": "cisco_ios", "os": "vios", "role": "router"}
        ],
        "links": [
            {"src_node": "R1", "src_if": "e0/0", "dst_node": "R2", "dst_if": "e0/1"}
        ]
    })

@pytest.mark.asyncio
async def test_topology_analyzer_eveng(mock_llm_json):
    dummy_llm = MagicMock()
    analyzer = TopologyAnalyzer(llm=dummy_llm)
    
    with patch("evaluator.topology.analyzer.create_react_agent") as mock_create_agent:
        mock_agent = AsyncMock()
        mock_agent.ainvoke.return_value = {
            "messages": [AIMessage(content=mock_llm_json)]
        }
        mock_create_agent.return_value = mock_agent
        
        graph = await analyzer.analyze_from_eveng("/test.unl")
        
        assert graph.source == "eveng"
        assert len(graph.nodes) == 2
        assert graph.nodes[0].name == "R1"
        assert graph.nodes[0].vendor == "cisco_ios"
        
        assert len(graph.links) == 1
        assert graph.links[0].src_node == "R1"
        assert graph.links[0].dst_node == "R2"

@pytest.mark.asyncio
async def test_topology_analyzer_image(mock_llm_json):
    dummy_llm = AsyncMock()
    dummy_llm.ainvoke.return_value = AIMessage(content=mock_llm_json)
    analyzer = TopologyAnalyzer(llm=dummy_llm)
    
    with patch("builtins.open", new_callable=MagicMock) as mock_open:
        mock_open.return_value.__enter__.return_value.read.return_value = b"fake_image_data"
        graph = await analyzer.analyze_from_image("/fake/image.png")
        
        assert graph.source == "image"
        assert len(graph.nodes) == 2
        assert len(graph.links) == 1

@pytest.mark.asyncio
async def test_graph_builder():
    graph = CanonicalGraph(
        nodes=[
            NodeInfo(id="1", name="R1", vendor="cisco_ios", role="router"),
            NodeInfo(id="2", name="R2", vendor="cisco_ios", role="router")
        ],
        links=[LinkInfo(src_node="R1", src_if="e0/0", dst_node="R2", dst_if="e0/1")]
    )
    
    nx_graph = TopologyGraphBuilder.build_networkx_graph(graph)
    
    assert "R1" in nx_graph
    assert "R2" in nx_graph
    assert nx_graph.has_edge("R1", "R2")
    assert nx_graph.has_edge("R2", "R1")
