import sys
import os
from pathlib import Path
from typing import List

# Add the project root to sys.path
sys.path.append(str(Path(__file__).parent.parent))

from net_deepagent import filter_tools_by_category, _bare_name, _is_main_agent_tool


class MockTool:
    def __init__(self, name):
        self.name = name


# ---------------------------------------------------------------------------
# _bare_name helper
# ---------------------------------------------------------------------------

def test_bare_name_strips_prefix():
    assert _bare_name("network_tools_server__net_ping") == "net_ping"
    assert _bare_name("eve-ng__eveng_start_node") == "eveng_start_node"


def test_bare_name_no_prefix_unchanged():
    assert _bare_name("net_ping") == "net_ping"
    assert _bare_name("aws_list_buckets") == "aws_list_buckets"


def test_bare_name_multiple_separators():
    # Only first __ stripped
    assert _bare_name("server__tool__sub") == "tool__sub"


def test_episodic_memory_tools_are_specialist_only_with_or_without_mcp_prefix():
    assert not _is_main_agent_tool(MockTool("memory_episode_open"))
    assert not _is_main_agent_tool(MockTool("network_tools_server__memory_episode_add_step"))
    assert _is_main_agent_tool(MockTool("execute_shell_command"))


# ---------------------------------------------------------------------------
# filter_tools_by_category — unprefixed names (original behaviour)
# ---------------------------------------------------------------------------

def _make_standard_tools():
    return [
        MockTool("aws_configure"),
        MockTool("azure_list_vms"),
        MockTool("gcp_bucket_create"),
        MockTool("cloud_status"),
        MockTool("net_ping"),
        MockTool("net_traceroute"),
        MockTool("read_network_diagram"),
        MockTool("read_design_document"),
        MockTool("datacentre_power_cycle"),
        MockTool("isp_route_check"),
        MockTool("random_tool"),
    ]


def test_filtering_unprefixed():
    tools = _make_standard_tools()

    cloud_tools = filter_tools_by_category(tools, 'cloud')
    assert len(cloud_tools) == 4
    assert all(any(kw in t.name for kw in ['aws', 'azure', 'gcp', 'cloud']) for t in cloud_tools)

    lan_tools = filter_tools_by_category(tools, 'lan')
    assert len(lan_tools) == 2
    assert all(t.name.startswith('net_') for t in lan_tools)

    design_tools = filter_tools_by_category(tools, 'design')
    assert len(design_tools) == 2
    assert all(any(kw in t.name for kw in ['diagram', 'design']) for t in design_tools)

    dc_tools = filter_tools_by_category(tools, 'datacenter')
    assert len(dc_tools) == 1
    assert dc_tools[0].name == "datacentre_power_cycle"

    isp_tools = filter_tools_by_category(tools, 'isp')
    assert len(isp_tools) == 1
    assert isp_tools[0].name == "isp_route_check"

    # Main agent exclusion logic
    main_agent_tools = [
        t for t in tools
        if not any(t.name.lower().startswith(p)
                   for p in ['net_', 'isp_', 'datacentre_'])
    ]
    assert len(main_agent_tools) == 7
    assert all(not t.name.startswith(('net_', 'isp_', 'datacentre_')) for t in main_agent_tools)

    print("Unprefixed filtering tests passed!")


# ---------------------------------------------------------------------------
# filter_tools_by_category — prefixed names (MCP server prefix enabled)
# ---------------------------------------------------------------------------

def _make_prefixed_tools():
    """Same logical tools but with 'network_tools_server__' prefix."""
    prefix = "network_tools_server__"
    return [
        MockTool(f"{prefix}aws_configure"),
        MockTool(f"{prefix}azure_list_vms"),
        MockTool(f"{prefix}gcp_bucket_create"),
        MockTool(f"{prefix}cloud_status"),
        MockTool(f"{prefix}net_ping"),
        MockTool(f"{prefix}net_traceroute"),
        MockTool(f"{prefix}read_network_diagram"),
        MockTool(f"{prefix}read_design_document"),
        MockTool(f"{prefix}datacentre_power_cycle"),
        MockTool(f"{prefix}isp_route_check"),
        MockTool(f"{prefix}random_tool"),
    ]


def test_filtering_prefixed_cloud():
    prefixed = _make_prefixed_tools()
    cloud_tools = filter_tools_by_category(prefixed, 'cloud')
    assert len(cloud_tools) == 4, f"Expected 4 cloud tools, got {len(cloud_tools)}"


def test_filtering_prefixed_lan():
    prefixed = _make_prefixed_tools()
    lan_tools = filter_tools_by_category(prefixed, 'lan')
    assert len(lan_tools) == 2, f"Expected 2 LAN tools, got {len(lan_tools)}"


def test_filtering_prefixed_design():
    prefixed = _make_prefixed_tools()
    design_tools = filter_tools_by_category(prefixed, 'design')
    assert len(design_tools) == 2, f"Expected 2 design tools, got {len(design_tools)}"


def test_filtering_prefixed_datacenter():
    prefixed = _make_prefixed_tools()
    dc_tools = filter_tools_by_category(prefixed, 'datacenter')
    assert len(dc_tools) == 1
    assert "datacentre_power_cycle" in dc_tools[0].name


def test_filtering_prefixed_isp():
    prefixed = _make_prefixed_tools()
    isp_tools = filter_tools_by_category(prefixed, 'isp')
    assert len(isp_tools) == 1
    assert "isp_route_check" in isp_tools[0].name


def test_filtering_mixed_prefixes():
    """Mixing prefixed (network_tools_server) and non-prefixed (eve-ng) tools."""
    tools = [
        MockTool("network_tools_server__net_ping"),   # prefixed LAN
        MockTool("eve-ng__eveng_start_node"),          # prefixed lab
        MockTool("net_traceroute"),                    # plain LAN
        MockTool("rest_api_call"),
        MockTool("network_tools_server__rest_api_call"),
        MockTool("rest_api_inspect_env"),               # not granted to LAN
        MockTool("aws_list"),                          # plain cloud
    ]
    lan_tools = filter_tools_by_category(tools, 'lan')
    assert {t.name for t in lan_tools} == {
        "network_tools_server__net_ping", "net_traceroute",
        "rest_api_call", "network_tools_server__rest_api_call",
    }

    lab_tools = filter_tools_by_category(tools, 'lab')
    assert len(lab_tools) == 1
    assert "eveng_start_node" in lab_tools[0].name

    cloud_tools = filter_tools_by_category(tools, 'cloud')
    assert len(cloud_tools) == 1


if __name__ == "__main__":
    test_bare_name_strips_prefix()
    test_bare_name_no_prefix_unchanged()
    test_bare_name_multiple_separators()
    test_filtering_unprefixed()
    test_filtering_prefixed_cloud()
    test_filtering_prefixed_lan()
    test_filtering_prefixed_design()
    test_filtering_prefixed_datacenter()
    test_filtering_prefixed_isp()
    test_filtering_mixed_prefixes()
    print("All tool filtering tests passed!")
