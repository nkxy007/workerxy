import asyncio
import os
import sys
import warnings
from unittest.mock import AsyncMock, patch, MagicMock
from pathlib import Path
from langchain_core.messages import HumanMessage

# Add workspace root to path
sys.path.append(os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))


def _make_mock_load_mcp_tools(tools=None):
    """Return a coroutine mock that resolves to *tools* (default empty list)."""
    return AsyncMock(return_value=tools or [])


# ---------------------------------------------------------------------------
# Test: mcp_server_urls as a list (new API)
# ---------------------------------------------------------------------------

@patch("net_deepagent.load_mcp_tools", new_callable=lambda: lambda: AsyncMock(return_value=[]))
async def test_agent_integration_list_urls(mock_load):
    from net_deepagent import create_network_agent

    print("Initializing agent with mcp_server_urls=[...] (new list API)...")
    agent = await create_network_agent(
        mcp_server_urls=["http://localhost:8000/mcp", "http://localhost:8001/mcp"],
        main_model_name="gpt-5.1",
        subagent_model_name="gpt-5-mini-minimal",
        design_model_name="gpt-5.1",
    )
    assert agent is not None
    print("  ✓ Agent created successfully with list of URLs")

    # load_mcp_tools should have been called with extra_servers containing 2 entries
    call_kwargs = mock_load.call_args.kwargs if mock_load.call_args else {}
    extra = call_kwargs.get("extra_servers") or []
    assert len(extra) == 2, f"Expected 2 extra_servers, got {extra}"
    print("  ✓ extra_servers correctly populated with 2 runtime URLs")


# ---------------------------------------------------------------------------
# Test: backward-compat mcp_server_url alias (single string, old API)
# ---------------------------------------------------------------------------

@patch("net_deepagent.load_mcp_tools", new_callable=lambda: lambda: AsyncMock(return_value=[]))
async def test_agent_integration_backward_compat(mock_load):
    from net_deepagent import create_network_agent

    print("Initializing agent with deprecated mcp_server_url=... (backward-compat)...")
    with warnings.catch_warnings(record=True) as w:
        warnings.simplefilter("always")
        agent = await create_network_agent(
            mcp_server_url="http://localhost:8000/mcp",  # old param
            main_model_name="gpt-5.1",
            subagent_model_name="gpt-5-mini-minimal",
            design_model_name="gpt-5.1",
        )
    assert agent is not None
    print("  ✓ Agent created successfully via deprecated alias")

    dep_warnings = [x for x in w if issubclass(x.category, DeprecationWarning)]
    assert len(dep_warnings) >= 1, "Expected a DeprecationWarning for mcp_server_url"
    print("  ✓ DeprecationWarning emitted as expected")


# ---------------------------------------------------------------------------
# Test: default (no URLs given — relies solely on config/mcp_servers.json)
# ---------------------------------------------------------------------------

@patch("net_deepagent.load_mcp_tools", new_callable=lambda: lambda: AsyncMock(return_value=[]))
async def test_agent_integration_no_urls(mock_load):
    from net_deepagent import create_network_agent

    print("Initializing agent with no URLs (config-only)...")
    agent = await create_network_agent(
        main_model_name="gpt-5.1",
        subagent_model_name="gpt-5-mini-minimal",
        design_model_name="gpt-5.1",
    )
    assert agent is not None

    call_kwargs = mock_load.call_args.kwargs if mock_load.call_args else {}
    assert call_kwargs.get("extra_servers") is None, "No extra_servers expected"
    print("  ✓ Agent created with config-only MCP loading (extra_servers=None)")


if __name__ == "__main__":
    from utils.credentials_helper import get_credential, get_helper
    get_helper()

    asyncio.run(test_agent_integration_list_urls())
    asyncio.run(test_agent_integration_backward_compat())
    asyncio.run(test_agent_integration_no_urls())
    print("\nAll integration tests passed!")

