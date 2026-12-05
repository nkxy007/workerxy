"""
utils/mcp_tool_loader.py
========================
Async helper that loads MCP tools from a JSON config file and merges
a user-level override file on top.

Loading order (later entries take precedence for the same server ``name``):

1. **Project config** – ``config/mcp_servers.json`` (bundled with the repo)
2. **User config**    – ``~/.net-deepagent/mcp/servers.json`` (optional; per-user)
3. **Runtime extra**  – servers passed programmatically via ``mcp_server_urls=``

Config schema (same for both files):

.. code-block:: json

    {
      "servers": [
        {
          "name": "network_tools_server",
          "url": "http://localhost:8080/mcp",
          "transport": "streamable_http",
          "enabled": true,
          "prefix": true,
          "critical": true,
          "description": "..."
        }
      ]
    }

User config notes
-----------------
* If a user entry shares a ``name`` with a project entry, the user entry wins
  (full replacement — not a deep merge of fields).
* Setting ``"enabled": false`` in the user config effectively disables a
  project-defined server without modifying the repo.
* New entries in the user config are appended after the project entries.
"""

from __future__ import annotations

import copy
import json
import logging
import warnings
from pathlib import Path
from typing import Any

from langchain_core.tools import BaseTool
from langchain_mcp_adapters.client import MultiServerMCPClient

logger = logging.getLogger("net_deepagent.mcp_tool_loader")

# ---------------------------------------------------------------------------
# Default config path (relative to the project root)
# ---------------------------------------------------------------------------
_DEFAULT_CONFIG = Path(__file__).parent.parent / "config" / "mcp_servers.json"

# Phase 2: user-level override — lives outside the repo so it is never committed.
_USER_CONFIG = Path.home() / ".net-deepagent" / "mcp" / "servers.json"

# Template shipped alongside the project — copied to _USER_CONFIG on first run.
_USER_CONFIG_TEMPLATE = Path(__file__).parent.parent / "config" / "mcp_servers_user_template.json"


# ---------------------------------------------------------------------------
# Public exception
# ---------------------------------------------------------------------------

class MCPServerUnavailableError(RuntimeError):
    """
    Raised when a **critical** MCP server cannot be reached at startup.

    Attributes
    ----------
    server_name : str
        The FastMCP server name (e.g. ``"network_tools_server"``).
    url : str
        The URL that was attempted.
    cause : BaseException
        The underlying root exception (unwrapped from any ExceptionGroup).
    """

    def __init__(self, server_name: str, url: str, cause: BaseException) -> None:
        self.server_name = server_name
        self.url = url
        self.cause = cause
        super().__init__(
            f"MCP server '{server_name}' is unavailable at {url}: "
            f"{type(cause).__name__}: {cause}"
        )


def _unwrap_exception_group(exc: BaseException) -> BaseException:
    """
    Recursively unwrap a (Base)ExceptionGroup to find the first leaf exception.

    anyio wraps connection errors in ``ExceptionGroup`` / ``BaseExceptionGroup``
    when they originate inside a task group.  This helper peels those layers
    away so we can log and raise a meaningful single exception instead of the
    entire group tree.

    If *exc* is not a group, it is returned unchanged.
    """
    # Python 3.11+ ExceptionGroup / BaseExceptionGroup
    if isinstance(exc, BaseExceptionGroup):
        # Recurse into the first sub-exception
        if exc.exceptions:
            return _unwrap_exception_group(exc.exceptions[0])
    return exc


def _ensure_user_config_dir() -> None:
    """
    Guarantee that ``~/.net-deepagent/mcp/`` exists and that the user config
    file is present.

    Called once at the start of every :func:`load_mcp_tools` invocation.

    Behaviour
    ---------
    * Creates ``~/.net-deepagent/mcp/`` (and any missing parents) if absent.
    * If ``~/.net-deepagent/mcp/servers.json`` does not exist **and** a project
      template is available at ``config/mcp_servers_user_template.json``, the
      template is copied there so the user has an annotated starting point.
    * If the file already exists it is **never** overwritten.
    * All errors are caught and logged as warnings — a missing user config is
      always treated as “no overrides”, never as a fatal error.
    """
    user_cfg = _USER_CONFIG
    user_dir = user_cfg.parent

    try:
        user_dir.mkdir(parents=True, exist_ok=True)
        logger.debug(f"User MCP config directory ensured: {user_dir}")
    except OSError as exc:
        logger.warning(f"Could not create user MCP config directory {user_dir}: {exc}")
        return

    if user_cfg.exists():
        return  # already present — do not overwrite

    # First run: copy the template so the user has an annotated starting point.
    if _USER_CONFIG_TEMPLATE.exists():
        import shutil
        try:
            shutil.copy2(_USER_CONFIG_TEMPLATE, user_cfg)
            logger.info(
                f"Created user MCP config from template: {user_cfg}\n"
                f"  All example servers are disabled by default.\n"
                f"  Edit {user_cfg} to add your own MCP servers."
            )
        except OSError as exc:
            logger.warning(f"Could not copy MCP config template to {user_cfg}: {exc}")
    else:
        logger.debug(
            f"No template found at {_USER_CONFIG_TEMPLATE}; "
            f"user config will be created on demand."
        )


# ---------------------------------------------------------------------------
# Naming helpers
# ---------------------------------------------------------------------------

def _bare_name(tool_name: str) -> str:
    """
    Strip the MCP server prefix from a tool name.

    When MCP tool prefixing is enabled, tools are renamed as
    ``{server_name}__{original_name}`` (e.g. ``network_tools_server__net_ping``).
    This helper returns just the original name so that category filtering works
    identically regardless of whether prefixes are active.

    Examples::

        _bare_name('network_tools_server__net_ping') == 'net_ping'
        _bare_name('net_ping')                       == 'net_ping'
    """
    return tool_name.split("__", 1)[-1]

def load_server_config(config_path: str | Path = _DEFAULT_CONFIG) -> list[dict[str, Any]]:
    """
    Read and return the list of **all** server entries from a single JSON config file
    (both enabled and disabled — filtering is done by :func:`merge_server_configs`).

    Args:
        config_path: Path to the JSON config file.

    Returns:
        Raw list of server entry dicts (unfiltered).
    """
    config_path = Path(config_path)
    if not config_path.exists():
        logger.debug(f"MCP config file not found: {config_path} — skipping.")
        return []

    with config_path.open() as f:
        data = json.load(f)

    servers = data.get("servers", [])
    logger.info(f"Read {len(servers)} server entry(ies) from {config_path}")
    return servers


def load_user_config(user_config_path: str | Path = _USER_CONFIG) -> list[dict[str, Any]]:
    """
    Read the user-level MCP server config from *user_config_path*.

    Returns an empty list (silently) if the file does not exist — the user
    config is entirely optional.

    Args:
        user_config_path: Path to ``~/.net-deepagent/mcp/servers.json``.

    Returns:
        Raw list of server entry dicts from the user config.
    """
    user_config_path = Path(user_config_path)
    if not user_config_path.exists():
        logger.debug(f"User MCP config not found at {user_config_path} — no user overrides.")
        return []

    servers = load_server_config(user_config_path)
    logger.info(f"User config loaded: {len(servers)} entry(ies) from {user_config_path}")
    return servers


def merge_server_configs(
    project_config_path: str | Path = _DEFAULT_CONFIG,
    user_config_path: str | Path = _USER_CONFIG,
    include_disabled: bool = False
) -> list[dict[str, Any]]:
    """
    Merge project and user server configs, then filter to enabled entries only.

    Merge rules:
    * Project entries come first.
    * If a user entry has the same ``name`` as a project entry, the user entry
      **replaces** the project entry entirely (override semantics).
    * User entries with a new ``name`` are **appended** after the project entries.
    * Only entries with ``"enabled": true`` (the default) are returned.

    Args:
        project_config_path: Path to the bundled project config.
        user_config_path:    Path to the user-level override config.
        include_disabled:    If True, returns all servers including disabled ones.

    Returns:
        Merged, enabled-only list of server entry dicts.
    """
    project_servers = load_server_config(project_config_path)
    user_servers = load_user_config(user_config_path)

    if not user_servers:
        # Fast path — nothing to merge.
        enabled = [s for s in project_servers if s.get("enabled", True)]
        logger.info(f"No user overrides; returning {len(enabled)} enabled project server(s)")
        return enabled

    # Build an ordered dict of project entries keyed by name.
    merged: dict[str, dict[str, Any]] = {s["name"]: s for s in project_servers if "name" in s}

    overridden, appended = 0, 0
    for user_entry in user_servers:
        _ensure_name(user_entry)  # derive name if missing
        name = user_entry["name"]
        if name in merged:
            logger.info(f"User config overrides project entry for server '{name}'")
            merged[name] = user_entry
            overridden += 1
        else:
            merged[name] = user_entry
            appended += 1
            logger.info(f"User config appends new server '{name}'")

    if overridden:
        logger.info(f"User config overrode {overridden} project server(s)")
    if appended:
        logger.info(f"User config added {appended} new server(s)")

    if include_disabled:
        enabled = list(merged.values())
        logger.info(f"Merged config: {len(merged)} total server(s) (including disabled)")
    else:
        enabled = [s for s in merged.values() if s.get("enabled", True)]
        logger.info(f"Merged config: {len(merged)} total server(s), {len(enabled)} enabled")
        
    return enabled


def _prefix_tools(tools: list[BaseTool], server_name: str) -> list[BaseTool]:
    """
    Return copies of *tools* with names (and descriptions) prefixed by *server_name*.

    The prefix format is:  ``{server_name}__{original_name}``

    Args:
        tools: List of tools to prefix.
        server_name: The FastMCP server name used as the prefix.

    Returns:
        New list of tools with mutated names/descriptions.
    """
    prefixed = []
    for t in tools:
        # Shallow-copy the tool so we don't mutate shared objects.
        t_copy = copy.copy(t)
        t_copy.name = f"{server_name}__{t.name}"
        t_copy.description = f"[{server_name}] {t.description}"
        prefixed.append(t_copy)
        logger.debug(f"Prefixed tool: {t.name!r} → {t_copy.name!r}")
    return prefixed


async def load_mcp_tools(
    config_path: str | Path = _DEFAULT_CONFIG,
    prefix_mcp_tools: bool = True,
    extra_servers: list[dict[str, Any]] | None = None,
    server_entries: list[dict[str, Any]] | None = None,
) -> list[BaseTool]:
    """
    Load tools from all enabled MCP servers defined in *config_path*.

    Args:
        config_path:      Path to ``mcp_servers.json``.
        prefix_mcp_tools: Global toggle — when ``True``, each server's tools are
                          prefixed with ``{server_name}__`` (unless the server entry
                          sets ``"prefix": false``).
        extra_servers:    Additional server entries injected at runtime (e.g. from a
                          ``--mcp-server`` CLI flag or ``mcp_server_urls=``).
                          They are appended *after* config-file servers and follow the
                          same schema.  If ``"name"`` is absent the URL host+port is
                          used as a synthetic name.
        server_entries:   Optional request-scoped, fully resolved server list. When
                          provided, bundled and user configuration files are not read.
                          ``None`` preserves the legacy Streamlit/CLI/TUI behavior.

    Returns:
        Flat list of (optionally prefixed) ``BaseTool`` objects.

    Raises:
        Exception: Re-raised for any server whose entry has ``"critical": true``
                   and whose connection fails.
    """
    if server_entries is None:
        _ensure_user_config_dir()   # legacy config discovery and bootstrap
        servers = merge_server_configs(
            project_config_path=config_path,
            user_config_path=_USER_CONFIG,
        )
    else:
        # Copy request data before deriving names so caller-owned policy state is
        # never mutated by the loader.
        servers = [dict(entry) for entry in server_entries if entry.get("enabled", True)]
        for entry in servers:
            _ensure_name(entry)
        logger.info("Using %d request-scoped MCP server entry(ies)", len(servers))

    # Append runtime-injected servers (e.g. from mcp_server_urls kwarg).
    if extra_servers:
        for entry in extra_servers:
            _ensure_name(entry)
        servers = servers + extra_servers
        logger.info(f"Appended {len(extra_servers)} runtime-injected server(s)")

    all_tools: list[BaseTool] = []
    connected_servers: list[str] = []

    for entry in servers:
        server_name = entry["name"]
        url = entry["url"]
        transport = entry.get("transport", "streamable_http")
        should_prefix = prefix_mcp_tools and entry.get("prefix", True)
        is_critical = entry.get("critical", False)

        logger.info(f"Connecting to MCP server '{server_name}' at {url} "
                    f"(prefix={should_prefix}, critical={is_critical})")
        try:
            client = MultiServerMCPClient(
                {
                    server_name: {
                        "url": url,
                        "transport": transport,
                    }
                }
            )
            tools = list(await client.get_tools())
            # MCP application errors must reach the model as failed ToolMessages
            # so it can continue diagnosis. BaseTool catches ToolException only;
            # transport/session exceptions still propagate without replay.
            for index, tool in enumerate(tools):
                if isinstance(tool, BaseTool) and tool.handle_tool_error is False:
                    tool = copy.copy(tool)
                    tool.handle_tool_error = True
                    tools[index] = tool
            logger.info(f"✅ Connected to MCP server '{server_name}' at {url} (Got {len(tools)} tools)")
            connected_servers.append(server_name)

            if should_prefix:
                tools = _prefix_tools(tools, server_name)

            all_tools.extend(tools)

        except BaseException as exc:
            # Always re-raise keyboard/system signals immediately.
            if isinstance(exc, (KeyboardInterrupt, SystemExit)):
                raise

            # Unwrap anyio ExceptionGroup to get the real root cause
            # (e.g. httpx.ConnectError inside a TaskGroup).
            root_cause = _unwrap_exception_group(exc)

            if is_critical:
                logger.error(
                    f"MCP server '{server_name}' at {url} is unreachable. "
                    f"Root cause: {type(root_cause).__name__}: {root_cause}"
                )
                raise MCPServerUnavailableError(server_name, url, root_cause) from root_cause

            logger.warning(
                f"Optional MCP server '{server_name}' at {url} is unavailable — "
                f"skipping. {type(root_cause).__name__}: {root_cause}"
            )

    if connected_servers:
        logger.info(f"Total tools loaded: {len(all_tools)} across {len(connected_servers)} MCP server(s): {', '.join(connected_servers)}")
    else:
        logger.info("No MCP servers connected (0 tools loaded).")
        
    return all_tools


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------

def _ensure_name(entry: dict[str, Any]) -> None:
    """
    If *entry* has no ``"name"`` key, derive a synthetic one from the URL
    (e.g. ``"http://localhost:9000/mcp"`` → ``"localhost_9000"``).
    """
    if "name" in entry:
        return
    from urllib.parse import urlparse
    parsed = urlparse(entry.get("url", "unknown"))
    port_suffix = f"_{parsed.port}" if parsed.port else ""
    entry["name"] = f"{parsed.hostname or 'server'}{port_suffix}"
    logger.debug(f"Auto-derived server name: {entry['name']!r} from url {entry['url']!r}")
