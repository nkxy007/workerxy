"""
evaluator/topology/graph_builder.py
===================================
Converts CanonicalGraph to a NetworkX directed graph.
"""

import networkx as nx
from evaluator.topology.analyzer import CanonicalGraph

class TopologyGraphBuilder:
    @staticmethod
    def build_networkx_graph(canonical_graph: CanonicalGraph) -> nx.DiGraph:
        """
        Convert CanonicalGraph into a NetworkX DiGraph for structural analysis.
        """
        G = nx.DiGraph()
        
        # Add nodes
        for node in canonical_graph.nodes:
            G.add_node(
                node.name,
                id=node.id,
                ip=node.ip,
                vendor=node.vendor,
                os=node.os,
                role=node.role
            )
            
        # Add links (bidirectional since Ethernet links are typically full duplex)
        for link in canonical_graph.links:
            # We add an edge in both directions to represent physical connectivity
            G.add_edge(link.src_node, link.dst_node, src_if=link.src_if, dst_if=link.dst_if)
            G.add_edge(link.dst_node, link.src_node, src_if=link.dst_if, dst_if=link.src_if)
            
        return G
