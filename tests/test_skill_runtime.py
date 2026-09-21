from pathlib import Path
from types import SimpleNamespace

from utils.skill_runtime import resolve_authorized_skills, skill_runtime_fingerprint


def write_skill(root: Path, name: str, body: str = "Instructions") -> Path:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {name} workflow\n---\n\n{body}\n"
    )
    return folder


def test_runtime_skills_are_enabled_and_authorization_scoped(tmp_path, monkeypatch):
    write_skill(tmp_path, "network-troubleshooting")
    write_skill(tmp_path, "tshark")
    monkeypatch.setattr("utils.skill_runtime.get_skill_state", lambda name: name != "tshark")

    admin = SimpleNamespace(is_admin=True, capability_ids={"*"})
    engineer = SimpleNamespace(is_admin=False, capability_ids={"cap_skill_network-troubleshooting"})
    creator = SimpleNamespace(is_admin=False, capability_ids={"cap_skill_creator"})

    assert [Path(path).name for path in resolve_authorized_skills(admin, roots=[tmp_path])] == ["network-troubleshooting"]
    assert [Path(path).name for path in resolve_authorized_skills(engineer, roots=[tmp_path])] == ["network-troubleshooting"]
    assert resolve_authorized_skills(creator, roots=[tmp_path]) == []


def test_runtime_skill_fingerprint_changes_with_skill_content(tmp_path, monkeypatch):
    folder = write_skill(tmp_path, "network-troubleshooting", "First version")
    monkeypatch.setattr("utils.skill_runtime.skill_roots", lambda: [tmp_path])
    admin = SimpleNamespace(is_admin=True, capability_ids={"*"})

    first = skill_runtime_fingerprint(admin)
    (folder / "SKILL.md").write_text(
        "---\nname: network-troubleshooting\ndescription: workflow\n---\n\nSecond version\n"
    )

    assert skill_runtime_fingerprint(admin) != first
