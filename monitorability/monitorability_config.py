"""
monitorability/monitorability_config.py
=======================================
Feature-toggle helper for the Monitorability system.

Config file: ~/.net-deepagent/config/monitorability.json
  {"enabled": false}

Usage:
    from monitorability.monitorability_config import monitorability_enabled, set_monitorability_enabled

    if monitorability_enabled():
        await flight_recorder.record(...)
"""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger(__name__)

# ── Paths ──────────────────────────────────────────────────────────────────────
_CONFIG_DIR = Path.home() / ".net-deepagent" / "config"
_CONFIG_FILE = _CONFIG_DIR / "monitorability.json"

# ── In-process cache so we don't hit the filesystem on every agent turn ────────
_ENABLED_CACHE: Optional[bool] = None


def _load_config() -> dict:
    """Load raw config dict from disk. Returns defaults if file is missing/corrupt."""
    if _CONFIG_FILE.exists():
        try:
            return json.loads(_CONFIG_FILE.read_text())
        except (json.JSONDecodeError, OSError) as exc:
            logger.warning(f"[monitorability] Failed to read config ({exc}), using defaults.")
    return {"enabled": False}


def _save_config(data: dict) -> None:
    """Persist config dict to disk, creating parent directories as needed."""
    _CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    try:
        _CONFIG_FILE.write_text(json.dumps(data, indent=2))
    except OSError as exc:
        logger.error(f"[monitorability] Failed to write config: {exc}")


def monitorability_enabled() -> bool:
    """Return True if monitorability recording is currently active.

    The value is cached in-process after the first read so that guard clauses
    like ``if monitorability_enabled(): ...`` add negligible overhead when the
    feature is off.

    Returns:
        bool: True if the feature is enabled, False (default) otherwise.
    """
    global _ENABLED_CACHE
    if _ENABLED_CACHE is None:
        _ENABLED_CACHE = bool(_load_config().get("enabled", False))
        logger.debug(f"[monitorability] Feature enabled={_ENABLED_CACHE} (loaded from disk).")
    return _ENABLED_CACHE


def set_monitorability_enabled(value: bool) -> None:
    """Enable or disable monitorability recording and persist the change to disk.

    This updates both the in-process cache (takes effect immediately for this
    process) and the JSON config file (survives restarts and is picked up by
    future processes).

    Args:
        value: True to enable, False to disable.
    """
    global _ENABLED_CACHE
    _ENABLED_CACHE = bool(value)
    cfg = _load_config()
    cfg["enabled"] = _ENABLED_CACHE
    _save_config(cfg)
    logger.info(f"[monitorability] Feature {'ENABLED' if value else 'DISABLED'} and persisted to disk.")


def reset_cache() -> None:
    """Force the next call to ``monitorability_enabled()`` to re-read from disk.

    Useful in tests or when multiple processes may write the config concurrently.
    """
    global _ENABLED_CACHE
    _ENABLED_CACHE = None
