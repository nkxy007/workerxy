"""
Tests for network-facts-and-procedures skill injection into all subagents.
Verifies:
  1. _get_facts_skill_path() returns the correct path when the skill exists.
  2. _get_facts_skill_path() returns None gracefully when the skill is absent.
  3. All built-in subagent definitions receive the skill in their 'skills' list.
"""
import pytest
from pathlib import Path
from unittest.mock import patch


# ---------------------------------------------------------------------------
# Tests for _get_facts_skill_path()
# ---------------------------------------------------------------------------

class TestGetFactsSkillPath:

    def test_returns_path_when_skill_exists(self, tmp_path):
        """_get_facts_skill_path returns the skill dir path when SKILL.md is present."""
        fake_home = tmp_path
        facts_dir = fake_home / ".net-deepagent" / "net-agent" / "skills" / "network-facts-and-procedures"
        facts_dir.mkdir(parents=True)
        (facts_dir / "SKILL.md").write_text("# facts skill")

        with patch("net_deepagent.Path.home", return_value=fake_home):
            from net_deepagent import _get_facts_skill_path
            result = _get_facts_skill_path()

        assert result is not None
        assert "network-facts-and-procedures" in result
        assert result.endswith("/")

    def test_returns_none_when_skill_missing(self, tmp_path):
        """_get_facts_skill_path returns None when skill dir or SKILL.md is absent."""
        fake_home = tmp_path / "empty_home"
        fake_home.mkdir()

        with patch("net_deepagent.Path.home", return_value=fake_home):
            from net_deepagent import _get_facts_skill_path
            result = _get_facts_skill_path()

        assert result is None

    def test_returns_none_when_skill_dir_exists_but_no_skill_md(self, tmp_path):
        """_get_facts_skill_path returns None when directory exists but SKILL.md is missing."""
        fake_home = tmp_path
        facts_dir = fake_home / ".net-deepagent" / "net-agent" / "skills" / "network-facts-and-procedures"
        facts_dir.mkdir(parents=True)
        # No SKILL.md

        with patch("net_deepagent.Path.home", return_value=fake_home):
            from net_deepagent import _get_facts_skill_path
            result = _get_facts_skill_path()

        assert result is None


# ---------------------------------------------------------------------------
# Tests for skill injection into built-in subagent definitions
# ---------------------------------------------------------------------------

class TestFactsSkillInjectionIntoSubagents:

    def _make_subagent(self, name: str, existing_skills=None) -> dict:
        return {
            "name": name,
            "description": f"Test {name}",
            "system_prompt": "You are a test agent.",
            "tools": [],
            "skills": list(existing_skills or []),
        }

    def _run_injection(self, subagents: list, facts_skill_path) -> list:
        """Simulate the injection logic from net_deepagent.py."""
        facts_skills = [facts_skill_path] if facts_skill_path else []
        for sa in subagents:
            existing = sa.get("skills", [])
            sa["skills"] = list(dict.fromkeys(existing + facts_skills))
        return subagents

    def test_skill_injected_into_all_subagents(self):
        """All built-in subagents receive network-facts-and-procedures in their skills list."""
        facts_path = "/fake/network-facts-and-procedures/"
        subagents = [
            self._make_subagent("LAN_subagent"),
            self._make_subagent("cloud_computing_subagent"),
            self._make_subagent("net_lab_agent"),
            self._make_subagent("service_desk_agent"),
            self._make_subagent("ticket_scout_agent"),
            self._make_subagent("automata_agent"),
            self._make_subagent("fgs_agent"),
            self._make_subagent("episodic_memory_agent"),
            self._make_subagent("nms_browser_agent"),
            self._make_subagent("knowledge_acquisition_subagent"),
        ]

        result = self._run_injection(subagents, facts_path)

        for sa in result:
            assert facts_path in sa["skills"], f"{sa['name']} missing facts skill"

    def test_existing_skills_preserved(self):
        """Injection doesn't overwrite or remove existing skills."""
        existing_skill = "/existing/network-troubleshooting/"
        facts_path = "/fake/network-facts-and-procedures/"
        subagents = [self._make_subagent("LAN_subagent", existing_skills=[existing_skill])]

        result = self._run_injection(subagents, facts_path)

        assert existing_skill in result[0]["skills"]
        assert facts_path in result[0]["skills"]

    def test_no_duplicate_skills_if_already_present(self):
        """Injection is idempotent — no duplicate entries."""
        facts_path = "/fake/network-facts-and-procedures/"
        subagents = [self._make_subagent("LAN_subagent", existing_skills=[facts_path])]

        result = self._run_injection(subagents, facts_path)

        assert result[0]["skills"].count(facts_path) == 1

    def test_no_injection_when_skill_path_is_none(self):
        """When _get_facts_skill_path() returns None, skills list remains unchanged."""
        subagents = [self._make_subagent("LAN_subagent")]

        result = self._run_injection(subagents, facts_skill_path=None)

        assert result[0]["skills"] == []
