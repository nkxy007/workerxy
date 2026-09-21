"""Runtime skill discovery and authorization shared by every WorkerXY entrypoint."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Iterable, Optional

from utils.skill_control import get_skill_state


def skill_roots(project_root: Optional[Path] = None) -> list[Path]:
    root = (project_root or Path(__file__).resolve().parents[1]).resolve()
    home_root = Path.home() / ".net-deepagent"
    candidates = [
        root / "skills",
        Path.cwd() / ".net-deepagent" / "skills",
        home_root / "skills",
        home_root / "net_deepagent" / "skills",
        home_root / "net-agent" / "skills",
    ]
    result: list[Path] = []
    for candidate in candidates:
        resolved = candidate.expanduser().resolve()
        if resolved not in result:
            result.append(resolved)
    return result


def skill_is_authorized(name: str, authz: Any | None) -> bool:
    if authz is None or bool(getattr(authz, "is_admin", False)):
        return True
    capabilities = set(getattr(authz, "capability_ids", set()) or set())
    return bool(
        "*" in capabilities
        or "cap_skill_*" in capabilities
        or f"cap_skill_{name}" in capabilities
    )


def resolve_authorized_skills(
    authz: Any | None = None,
    *,
    roots: Optional[Iterable[Path | str]] = None,
) -> list[str]:
    """Return enabled, authorized skill directories with user roots overriding bundled ones."""
    selected: dict[str, Path] = {}
    for raw_root in roots or skill_roots():
        base = Path(raw_root).expanduser().resolve()
        if not base.is_dir():
            continue
        candidates = [base] if (base / "SKILL.md").is_file() else sorted(base.iterdir())
        for folder in candidates:
            if not folder.is_dir() or not (folder / "SKILL.md").is_file():
                continue
            name = folder.name
            if get_skill_state(name) and skill_is_authorized(name, authz):
                selected[name] = folder.resolve()
    return [str(selected[name]) + "/" for name in sorted(selected)]


def filter_authorized_skill_paths(paths: Iterable[str], authz: Any | None) -> list[str]:
    """Validate declared subagent skill paths and apply state and RBAC gates."""
    result: list[str] = []
    for raw_path in paths:
        path = Path(raw_path).expanduser().resolve()
        name = path.name
        if (
            path.is_dir()
            and (path / "SKILL.md").is_file()
            and get_skill_state(name)
            and skill_is_authorized(name, authz)
        ):
            value = str(path) + "/"
            if value not in result:
                result.append(value)
    return result


def skill_runtime_fingerprint(authz: Any | None = None) -> str:
    """Fingerprint the effective skill set and contents for session-agent caching."""
    values = []
    for raw_path in resolve_authorized_skills(authz):
        path = Path(raw_path)
        skill_file = path / "SKILL.md"
        values.append({
            "name": path.name,
            "path": str(path),
            "content": hashlib.sha256(skill_file.read_bytes()).hexdigest(),
        })
    payload = json.dumps(values, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()
