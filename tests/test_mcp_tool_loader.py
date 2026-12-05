"""
tests/test_mcp_tool_loader.py
==============================
Unit tests for utils/mcp_tool_loader.py

Tests run under the test_langchain_env conda environment:
    conda run -n test_langchain_env pytest tests/test_mcp_tool_loader.py -v
"""

from __future__ import annotations

import json
import sys
import asyncio
import warnings
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch, mock_open

import pytest

# Add project root to path
sys.path.insert(0, str(Path(__file__).parent.parent))

from utils.mcp_tool_loader import (
    _bare_name,
    _ensure_name,
    _ensure_user_config_dir,
    _prefix_tools,
    _unwrap_exception_group,
    load_server_config,
    load_user_config,
    merge_server_configs,
    load_mcp_tools,
    MCPServerUnavailableError,
)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def make_tool(name: str, description: str = "A tool") -> MagicMock:
    """Create a mock BaseTool with the given name."""
    t = MagicMock()
    t.name = name
    t.description = description
    return t


def _sample_config(tmp_path: Path, servers: list[dict]) -> Path:
    """Write a temporary mcp_servers.json and return its path."""
    cfg = tmp_path / "mcp_servers.json"
    cfg.write_text(json.dumps({"servers": servers}))
    return cfg


# ---------------------------------------------------------------------------
# _bare_name
# ---------------------------------------------------------------------------

class TestBareName:
    def test_strips_double_underscore_prefix(self):
        assert _bare_name("network_tools_server__net_ping") == "net_ping"

    def test_strips_eve_ng_prefix(self):
        assert _bare_name("eve-ng__eveng_start_node") == "eveng_start_node"

    def test_no_prefix_unchanged(self):
        assert _bare_name("net_ping") == "net_ping"

    def test_multiple_separators_strips_only_first(self):
        # Only the first __ should be stripped
        assert _bare_name("server__tool__with__underscores") == "tool__with__underscores"

    def test_empty_string(self):
        assert _bare_name("") == ""


# ---------------------------------------------------------------------------
# _ensure_name
# ---------------------------------------------------------------------------

class TestEnsureName:
    def test_no_name_derived_from_url(self):
        entry = {"url": "http://localhost:9000/mcp"}
        _ensure_name(entry)
        assert entry["name"] == "localhost_9000"

    def test_existing_name_unchanged(self):
        entry = {"name": "my_server", "url": "http://localhost:9000/mcp"}
        _ensure_name(entry)
        assert entry["name"] == "my_server"

    def test_url_without_port(self):
        entry = {"url": "http://myhost/mcp"}
        _ensure_name(entry)
        assert entry["name"] == "myhost"


# ---------------------------------------------------------------------------
# _prefix_tools
# ---------------------------------------------------------------------------

class TestPrefixTools:
    def test_prefixes_tool_names(self):
        tools = [make_tool("net_ping"), make_tool("net_traceroute")]
        prefixed = _prefix_tools(tools, "network_tools_server")
        assert prefixed[0].name == "network_tools_server__net_ping"
        assert prefixed[1].name == "network_tools_server__net_traceroute"

    def test_prefixes_descriptions(self):
        tools = [make_tool("net_ping", "Ping a host")]
        prefixed = _prefix_tools(tools, "network_tools_server")
        assert "[network_tools_server]" in prefixed[0].description

    def test_does_not_mutate_original(self):
        original = make_tool("net_ping")
        _prefix_tools([original], "network_tools_server")
        assert original.name == "net_ping"  # original unchanged

    def test_empty_list(self):
        assert _prefix_tools([], "server") == []


# ---------------------------------------------------------------------------
# load_server_config
# ---------------------------------------------------------------------------

class TestLoadServerConfig:
    def test_returns_all_entries_including_disabled(self, tmp_path):
        """load_server_config now returns raw (unfiltered) entries; filtering is done by merge_server_configs."""
        cfg = _sample_config(tmp_path, [
            {"name": "a", "url": "http://a/mcp", "enabled": True},
            {"name": "b", "url": "http://b/mcp", "enabled": False},
            {"name": "c", "url": "http://c/mcp"},  # default enabled
        ])
        result = load_server_config(cfg)
        names = [s["name"] for s in result]
        # All three entries returned — enabled filtering happens in merge_server_configs
        assert "a" in names
        assert "b" in names
        assert "c" in names
        assert len(result) == 3

    def test_missing_config_returns_empty(self, tmp_path):
        result = load_server_config(tmp_path / "nonexistent.json")
        assert result == []

    def test_all_enabled(self, tmp_path):
        servers = [
            {"name": "x", "url": "http://x/mcp", "enabled": True},
            {"name": "y", "url": "http://y/mcp", "enabled": True},
        ]
        cfg = _sample_config(tmp_path, servers)
        result = load_server_config(cfg)
        assert len(result) == 2


# ---------------------------------------------------------------------------
# load_mcp_tools — core behaviour
# ---------------------------------------------------------------------------

class TestLoadMcpTools:

    @pytest.fixture(autouse=True)
    def _isolated_user_config(self, tmp_path, monkeypatch):
        """Core loader tests must never merge a developer's real MCP file."""
        user_config = tmp_path / "isolated-user-servers.json"
        user_config.write_text(json.dumps({"servers": []}))
        monkeypatch.setattr("utils.mcp_tool_loader._USER_CONFIG", user_config)

    def _mock_client(self, tools: list) -> MagicMock:
        """Return a mock MultiServerMCPClient that yields *tools* on get_tools()."""
        client = MagicMock()
        client.get_tools = AsyncMock(return_value=tools)
        return client

    @pytest.mark.asyncio
    async def test_tools_are_prefixed_when_enabled(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "network_tools_server", "url": "http://localhost:8080/mcp",
             "transport": "streamable_http", "enabled": True, "prefix": True, "critical": True}
        ])
        mock_tools = [make_tool("net_ping"), make_tool("net_traceroute")]

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_client(mock_tools)
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=True)

        assert len(result) == 2
        assert result[0].name == "network_tools_server__net_ping"
        assert result[1].name == "network_tools_server__net_traceroute"

    @pytest.mark.asyncio
    async def test_tools_not_prefixed_when_global_flag_false(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "network_tools_server", "url": "http://localhost:8080/mcp",
             "transport": "streamable_http", "enabled": True, "prefix": True, "critical": True}
        ])
        mock_tools = [make_tool("net_ping")]

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_client(mock_tools)
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        assert result[0].name == "net_ping"  # no prefix

    @pytest.mark.asyncio
    async def test_per_server_prefix_false_overrides_global_true(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "network_tools_server", "url": "http://localhost:8080/mcp",
             "transport": "streamable_http", "enabled": True, "prefix": False, "critical": True}
        ])
        mock_tools = [make_tool("net_ping")]

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_client(mock_tools)
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=True)

        assert result[0].name == "net_ping"  # server-level prefix=False wins

    @pytest.mark.asyncio
    async def test_disabled_server_is_skipped(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "active", "url": "http://a/mcp",
             "enabled": True, "prefix": True, "critical": True},
            {"name": "inactive", "url": "http://b/mcp",
             "enabled": False, "prefix": True, "critical": True},
        ])
        active_tools = [make_tool("tool_a")]
        inactive_tools = [make_tool("tool_b")]

        call_count = 0
        def make_client(config_dict):
            nonlocal call_count
            call_count += 1
            name = list(config_dict.keys())[0]
            tools = active_tools if name == "active" else inactive_tools
            return self._mock_client(tools)

        with patch("utils.mcp_tool_loader.MultiServerMCPClient", side_effect=make_client):
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        assert call_count == 1  # only the enabled server was contacted
        assert len(result) == 1
        assert result[0].name == "tool_a"

    @pytest.mark.asyncio
    async def test_request_scoped_entries_bypass_global_files_and_do_not_mutate_input(self):
        entries = [
            {"name": "selected", "url": "http://selected/mcp", "enabled": True, "prefix": True},
            {"name": "disabled", "url": "http://disabled/mcp", "enabled": False},
        ]
        original = json.loads(json.dumps(entries))

        with (
            patch("utils.mcp_tool_loader.merge_server_configs") as merge_configs,
            patch("utils.mcp_tool_loader._ensure_user_config_dir") as ensure_user_dir,
            patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient,
        ):
            MockClient.return_value = self._mock_client([make_tool("net_ping")])
            result = await load_mcp_tools(server_entries=entries)

        merge_configs.assert_not_called()
        ensure_user_dir.assert_not_called()
        assert MockClient.call_count == 1
        assert result[0].name == "selected__net_ping"
        assert entries == original

    @pytest.mark.asyncio
    async def test_non_critical_failure_is_swallowed(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "flaky", "url": "http://flaky/mcp",
             "enabled": True, "prefix": False, "critical": False},
        ])

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            client = MagicMock()
            client.get_tools = AsyncMock(side_effect=ConnectionError("refused"))
            MockClient.return_value = client
            # Should NOT raise
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        assert result == []

    @pytest.mark.asyncio
    async def test_critical_failure_raises(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "core", "url": "http://core/mcp",
             "enabled": True, "prefix": False, "critical": True},
        ])

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            client = MagicMock()
            client.get_tools = AsyncMock(side_effect=ConnectionError("refused"))
            MockClient.return_value = client
            with pytest.raises(MCPServerUnavailableError) as exc_info:
                await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        assert exc_info.value.server_name == "core"
        assert isinstance(exc_info.value.cause, ConnectionError)


    @pytest.mark.asyncio
    async def test_no_collision_with_two_servers_same_tool_name(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "server_a", "url": "http://a/mcp",
             "enabled": True, "prefix": True, "critical": False},
            {"name": "server_b", "url": "http://b/mcp",
             "enabled": True, "prefix": True, "critical": False},
        ])
        shared_tool_name = "ping"

        def make_client(config_dict):
            return self._mock_client([make_tool(shared_tool_name)])

        with patch("utils.mcp_tool_loader.MultiServerMCPClient", side_effect=make_client):
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=True)

        names = {t.name for t in result}
        assert "server_a__ping" in names
        assert "server_b__ping" in names
        assert len(names) == 2  # no collision

    @pytest.mark.asyncio
    async def test_extra_servers_appended(self, tmp_path):
        cfg = _sample_config(tmp_path, [
            {"name": "core", "url": "http://core/mcp",
             "enabled": True, "prefix": True, "critical": True},
        ])
        core_tools = [make_tool("core_tool")]
        extra_tools = [make_tool("extra_tool")]

        call_args: list[dict] = []

        def make_client(config_dict):
            call_args.append(config_dict)
            name = list(config_dict.keys())[0]
            return self._mock_client(core_tools if name == "core" else extra_tools)

        extra = [{"name": "runtime_server", "url": "http://runtime/mcp",
                  "transport": "streamable_http", "enabled": True,
                  "prefix": True, "critical": True}]

        with patch("utils.mcp_tool_loader.MultiServerMCPClient", side_effect=make_client):
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=True,
                                          extra_servers=extra)

        all_names = {t.name for t in result}
        assert "core__core_tool" in all_names
        assert "runtime_server__extra_tool" in all_names


# ---------------------------------------------------------------------------
# Exception handling: MCPServerUnavailableError & _unwrap_exception_group
# ---------------------------------------------------------------------------

class TestUnwrapExceptionGroup:
    def test_plain_exception_returned_unchanged(self):
        exc = ConnectionError("refused")
        assert _unwrap_exception_group(exc) is exc

    def test_single_level_group_unwrapped(self):
        inner = ConnectionError("refused")
        group = BaseExceptionGroup("group", [inner])
        assert _unwrap_exception_group(group) is inner

    def test_nested_group_fully_unwrapped(self):
        leaf = ConnectionError("refused")
        inner_group = BaseExceptionGroup("inner", [leaf])
        outer_group = BaseExceptionGroup("outer", [inner_group])
        assert _unwrap_exception_group(outer_group) is leaf

    def test_empty_group_returns_group_itself(self):
        group = BaseExceptionGroup("empty", [ValueError("x")])
        # Non-empty: still unwraps
        result = _unwrap_exception_group(group)
        assert isinstance(result, ValueError)


class TestExceptionHandling:

    @pytest.fixture(autouse=True)
    def _isolated_user_config(self, tmp_path, monkeypatch):
        user_config = tmp_path / "isolated-user-servers.json"
        user_config.write_text(json.dumps({"servers": []}))
        monkeypatch.setattr("utils.mcp_tool_loader._USER_CONFIG", user_config)
    def _mock_failing_client(self, exc: BaseException) -> MagicMock:
        client = MagicMock()
        client.get_tools = AsyncMock(side_effect=exc)
        return client

    @pytest.mark.asyncio
    async def test_critical_connection_error_raises_mcp_unavailable(self, tmp_path):
        """A ConnectError from a critical server raises MCPServerUnavailableError."""
        cfg = _sample_config(tmp_path, [
            {"name": "core", "url": "http://core/mcp",
             "enabled": True, "prefix": False, "critical": True},
        ])
        root = ConnectionError("All connection attempts failed")

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_failing_client(root)
            with pytest.raises(MCPServerUnavailableError) as exc_info:
                await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        err = exc_info.value
        assert err.server_name == "core"
        assert err.url == "http://core/mcp"
        assert isinstance(err.cause, ConnectionError)
        assert "core" in str(err)

    @pytest.mark.asyncio
    async def test_critical_exception_group_raises_mcp_unavailable(self, tmp_path):
        """An ExceptionGroup (from anyio TaskGroup) is unwrapped before raising."""
        cfg = _sample_config(tmp_path, [
            {"name": "core", "url": "http://core/mcp",
             "enabled": True, "prefix": False, "critical": True},
        ])
        root = ConnectionError("connect failed")
        group = BaseExceptionGroup("anyio group", [root])

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_failing_client(group)
            with pytest.raises(MCPServerUnavailableError) as exc_info:
                await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        err = exc_info.value
        # cause must be the leaf, not the group
        assert isinstance(err.cause, ConnectionError)
        assert not isinstance(err.cause, BaseExceptionGroup)

    @pytest.mark.asyncio
    async def test_optional_exception_group_does_not_raise(self, tmp_path):
        """An ExceptionGroup from an optional server is only logged, not raised."""
        cfg = _sample_config(tmp_path, [
            {"name": "optional", "url": "http://opt/mcp",
             "enabled": True, "prefix": False, "critical": False},
        ])
        root = ConnectionError("connect failed")
        group = BaseExceptionGroup("anyio group", [root])

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_failing_client(group)
            result = await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)

        assert result == []

    @pytest.mark.asyncio
    async def test_mcp_unavailable_error_is_not_raw_exception_group(self, tmp_path):
        """Callers catch MCPServerUnavailableError, not ExceptionGroup."""
        cfg = _sample_config(tmp_path, [
            {"name": "core", "url": "http://core/mcp",
             "enabled": True, "prefix": False, "critical": True},
        ])
        group = BaseExceptionGroup("anyio", [ConnectionError("refused")])

        with patch("utils.mcp_tool_loader.MultiServerMCPClient") as MockClient:
            MockClient.return_value = self._mock_failing_client(group)
            try:
                await load_mcp_tools(config_path=cfg, prefix_mcp_tools=False)
                pytest.fail("Should have raised")
            except MCPServerUnavailableError:
                pass  # correct
            except BaseExceptionGroup:
                pytest.fail("Should NOT raise raw ExceptionGroup")


# ---------------------------------------------------------------------------
# Phase 2: load_user_config & merge_server_configs
# ---------------------------------------------------------------------------

class TestLoadUserConfig:
    def test_returns_empty_when_file_missing(self, tmp_path):
        result = load_user_config(tmp_path / "nonexistent.json")
        assert result == []

    def test_returns_all_entries_unfiltered(self, tmp_path):
        """load_user_config returns ALL entries (enabled AND disabled)."""
        cfg = tmp_path / "servers.json"
        cfg.write_text(json.dumps({"servers": [
            {"name": "a", "url": "http://a/mcp", "enabled": True},
            {"name": "b", "url": "http://b/mcp", "enabled": False},
        ]}))
        result = load_user_config(cfg)
        # load_user_config delegates to load_server_config which returns raw (unfiltered) entries
        assert len(result) == 2


class TestMergeServerConfigs:
    def _write_cfg(self, path: Path, servers: list[dict]) -> None:
        path.write_text(json.dumps({"servers": servers}))

    def test_no_user_config_returns_enabled_project_servers(self, tmp_path):
        proj = tmp_path / "project.json"
        self._write_cfg(proj, [
            {"name": "a", "url": "http://a/mcp", "enabled": True},
            {"name": "b", "url": "http://b/mcp", "enabled": False},
        ])
        result = merge_server_configs(
            project_config_path=proj,
            user_config_path=tmp_path / "missing_user.json",
        )
        # Only enabled project servers returned
        assert len(result) == 1
        assert result[0]["name"] == "a"

    def test_user_appends_new_server(self, tmp_path):
        proj = tmp_path / "project.json"
        user = tmp_path / "user.json"
        self._write_cfg(proj, [
            {"name": "core", "url": "http://core/mcp", "enabled": True},
        ])
        self._write_cfg(user, [
            {"name": "my-private", "url": "http://private/mcp", "enabled": True},
        ])
        result = merge_server_configs(proj, user)
        names = [s["name"] for s in result]
        assert "core" in names
        assert "my-private" in names
        assert len(result) == 2

    def test_user_overrides_project_entry(self, tmp_path):
        proj = tmp_path / "project.json"
        user = tmp_path / "user.json"
        self._write_cfg(proj, [
            {"name": "core", "url": "http://core-old/mcp", "enabled": True, "critical": True},
        ])
        self._write_cfg(user, [
            # Same name, different URL — user wins
            {"name": "core", "url": "http://core-new/mcp", "enabled": True, "critical": False},
        ])
        result = merge_server_configs(proj, user)
        assert len(result) == 1
        assert result[0]["url"] == "http://core-new/mcp"
        assert result[0]["critical"] is False

    def test_user_disables_project_server_via_enabled_false(self, tmp_path):
        proj = tmp_path / "project.json"
        user = tmp_path / "user.json"
        self._write_cfg(proj, [
            {"name": "core", "url": "http://core/mcp", "enabled": True, "critical": True},
            {"name": "optional", "url": "http://opt/mcp", "enabled": True, "critical": False},
        ])
        # User disables 'core' without touching the project file
        self._write_cfg(user, [
            {"name": "core", "url": "http://core/mcp", "enabled": False},
        ])
        result = merge_server_configs(proj, user)
        names = [s["name"] for s in result]
        assert "core" not in names, "core should be disabled by user config"
        assert "optional" in names
        assert len(result) == 1

    def test_user_new_disabled_entry_not_in_result(self, tmp_path):
        proj = tmp_path / "project.json"
        user = tmp_path / "user.json"
        self._write_cfg(proj, [
            {"name": "core", "url": "http://core/mcp", "enabled": True},
        ])
        self._write_cfg(user, [
            {"name": "disabled-extra", "url": "http://extra/mcp", "enabled": False},
        ])
        result = merge_server_configs(proj, user)
        names = [s["name"] for s in result]
        assert "disabled-extra" not in names
        assert len(result) == 1

    def test_user_ordering_preserved(self, tmp_path):
        """Project servers come first, new user servers appended in order."""
        proj = tmp_path / "project.json"
        user = tmp_path / "user.json"
        self._write_cfg(proj, [
            {"name": "p1", "url": "http://p1/mcp", "enabled": True},
            {"name": "p2", "url": "http://p2/mcp", "enabled": True},
        ])
        self._write_cfg(user, [
            {"name": "u1", "url": "http://u1/mcp", "enabled": True},
            {"name": "u2", "url": "http://u2/mcp", "enabled": True},
        ])
        result = merge_server_configs(proj, user)
        names = [s["name"] for s in result]
        # Project servers first, then user servers
        assert names == ["p1", "p2", "u1", "u2"]


class TestRealUserConfig:
    """Template and isolated user-config checks without development home state."""

    def test_dummy_file_exists(self):
        user_cfg = Path(__file__).parent.parent / "config" / "mcp_servers_user_template.json"
        assert user_cfg.is_file(), "The packaged user-config template is missing"

    def test_dummy_file_all_entries_disabled(self):
        """The shipped dummy has all servers set to enabled=false."""
        # Validate the shipped template, never the operator's mutable live file.
        user_cfg = Path(__file__).parent.parent / "config" / "mcp_servers_user_template.json"
        if not user_cfg.exists():
            pytest.skip("User config not present")

        with user_cfg.open() as f:
            data = json.load(f)

        servers = data.get("servers", [])
        assert len(servers) > 0, "Dummy file should have at least one example entry"
        enabled = [s for s in servers if s.get("enabled", True)]
        assert len(enabled) == 0, (
            f"All dummy entries should be disabled, but found enabled: "
            f"{[s['name'] for s in enabled]}"
        )

    def test_merge_with_dummy_does_not_alter_project_servers(self, tmp_path):
        """When all user entries are disabled, merged result equals project's enabled servers."""
        proj = tmp_path / "project.json"
        proj.write_text(json.dumps({"servers": [
            {"name": "network_tools_server", "url": "http://localhost:8080/mcp",
             "enabled": True, "critical": True},
            {"name": "eve-ng", "url": "http://localhost:8001/mcp",
             "enabled": True, "critical": False},
        ]}))
        user_cfg = tmp_path / "user.json"
        user_cfg.write_text(json.dumps({"servers": [{"name": "disabled-example",
            "url": "http://localhost:9999/mcp", "enabled": False}]}))

        result = merge_server_configs(
            project_config_path=proj,
            user_config_path=user_cfg,
        )
        # All dummy user entries are disabled, so only project servers should appear
        names = {s["name"] for s in result}
        assert names == {"network_tools_server", "eve-ng"}


# ---------------------------------------------------------------------------
# _ensure_user_config_dir
# ---------------------------------------------------------------------------

class TestEnsureUserConfigDir:
    """Tests for the auto-create bootstrap helper."""

    def test_creates_directory_if_missing(self, tmp_path, monkeypatch):
        target_dir = tmp_path / ".net-deepagent" / "mcp"
        target_file = target_dir / "servers.json"

        # Point the module constants at tmp locations
        import utils.mcp_tool_loader as loader
        monkeypatch.setattr(loader, "_USER_CONFIG", target_file)
        monkeypatch.setattr(loader, "_USER_CONFIG_TEMPLATE", Path("/nonexistent/template.json"))

        assert not target_dir.exists()
        _ensure_user_config_dir()
        assert target_dir.exists(), "Directory should have been created"

    def test_idempotent_when_dir_exists(self, tmp_path, monkeypatch):
        """Calling twice must not raise and must not overwrite the file."""
        target_dir = tmp_path / ".net-deepagent" / "mcp"
        target_dir.mkdir(parents=True)
        target_file = target_dir / "servers.json"
        target_file.write_text('{"servers": []}')  # existing content

        import utils.mcp_tool_loader as loader
        monkeypatch.setattr(loader, "_USER_CONFIG", target_file)
        monkeypatch.setattr(loader, "_USER_CONFIG_TEMPLATE", Path("/nonexistent/template.json"))

        _ensure_user_config_dir()
        _ensure_user_config_dir()  # second call — must be a no-op
        assert target_file.read_text() == '{"servers": []}'

    def test_copies_template_on_first_run(self, tmp_path, monkeypatch):
        """When no user file exists but a template does, the template is copied."""
        target_dir = tmp_path / ".net-deepagent" / "mcp"
        target_file = target_dir / "servers.json"

        # Create a minimal template
        template = tmp_path / "template.json"
        template.write_text(json.dumps({"servers": [], "_copied": True}))

        import utils.mcp_tool_loader as loader
        monkeypatch.setattr(loader, "_USER_CONFIG", target_file)
        monkeypatch.setattr(loader, "_USER_CONFIG_TEMPLATE", template)

        _ensure_user_config_dir()

        assert target_file.exists(), "User config should have been created from template"
        data = json.loads(target_file.read_text())
        assert data.get("_copied") is True

    def test_does_not_overwrite_existing_file(self, tmp_path, monkeypatch):
        """If the user file already exists, the template must NOT overwrite it."""
        target_dir = tmp_path / ".net-deepagent" / "mcp"
        target_dir.mkdir(parents=True)
        target_file = target_dir / "servers.json"
        target_file.write_text(json.dumps({"servers": [], "_user_edited": True}))

        template = tmp_path / "template.json"
        template.write_text(json.dumps({"servers": [], "_copied": True}))

        import utils.mcp_tool_loader as loader
        monkeypatch.setattr(loader, "_USER_CONFIG", target_file)
        monkeypatch.setattr(loader, "_USER_CONFIG_TEMPLATE", template)

        _ensure_user_config_dir()

        data = json.loads(target_file.read_text())
        assert data.get("_user_edited") is True, "User file must not be overwritten"
        assert data.get("_copied") is None


@pytest.mark.asyncio
async def test_application_error_remains_a_failed_tool_message_without_aborting_graph():
    from langchain_core.tools import StructuredTool, ToolException
    from langchain_core.messages import AIMessage
    from langgraph.prebuilt import ToolNode
    async def diagnostic():
        raise ToolException("Diagnostic returned code 7")
    original=StructuredTool.from_function(coroutine=diagnostic,name="diagnostic",description="Fixture diagnostic")
    client=MagicMock();client.get_tools=AsyncMock(return_value=[original])
    with patch("utils.mcp_tool_loader.MultiServerMCPClient",return_value=client):
        tools=await load_mcp_tools(prefix_mcp_tools=False,server_entries=[{
            "name":"fixture","url":"http://unused.invalid/mcp","critical":True}])
    assert original.handle_tool_error is False
    assert tools[0].handle_tool_error is True
    from langgraph.graph import StateGraph, MessagesState, START, END
    builder=StateGraph(MessagesState);builder.add_node("tools",ToolNode(tools))
    builder.add_edge(START,"tools");builder.add_edge("tools",END)
    output=await builder.compile().ainvoke({"messages":[AIMessage(content="",tool_calls=[{
        "name":"diagnostic","args":{},"id":"call-1","type":"tool_call"}])]})
    assert output["messages"][-1].status=="error"
    assert "code 7" in output["messages"][-1].content


@pytest.mark.asyncio
async def test_transport_failure_is_not_converted_to_a_successful_tool_result():
    from langchain_core.tools import StructuredTool
    async def diagnostic():raise ConnectionError("fixture connection failed")
    original=StructuredTool.from_function(coroutine=diagnostic,name="diagnostic",description="Fixture diagnostic")
    client=MagicMock();client.get_tools=AsyncMock(return_value=[original])
    with patch("utils.mcp_tool_loader.MultiServerMCPClient",return_value=client):
        tools=await load_mcp_tools(prefix_mcp_tools=False,server_entries=[{
            "name":"fixture","url":"http://unused.invalid/mcp","critical":True}])
    with pytest.raises(ConnectionError):await tools[0].ainvoke({})
