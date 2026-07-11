import pytest
from utils.request_analyzer import HeuristicAnalyzer

def test_heuristic_detects_heavy_reasoning():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("analyze the root cause of this complex incident", {})
    assert req.reasoning_score >= 7

def test_heuristic_detects_tool_required():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("check the status of the router", {})
    assert req.tool_use_required is True

def test_heuristic_detects_coding():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("write a python script to parse config", {})
    assert req.coding_score >= 4
    assert req.detected_domain == "coding"

def test_heuristic_network_domain():
    analyzer = HeuristicAnalyzer()
    req = analyzer.analyze("why is the bgp session down on the lan switch?", {})
    assert req.detected_domain == "network"
