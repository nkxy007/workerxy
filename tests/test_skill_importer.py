"""
Tests for skill_importer.py
"""

import io
import tempfile
import zipfile
from pathlib import Path
from unittest.mock import MagicMock, patch
import pytest

from utils.skill_importer import (
    convert_github_url_to_raw,
    download_skill_from_url,
    load_skill_from_local_path,
    parse_skill_markdown,
    save_skill_package,
)

SAMPLE_SKILL_MD = """---
name: bgp-troubleshooter
description: Expert skill for diagnosing and fixing BGP peering issues.
license: Apache-2.0
compatibility: cisco-ios-xe, arista-eos
allowed-tools: run_command, check_ping
metadata:
  author: network-team
  version: 2.1.0
  owner: alice
  tags: [bgp, routing, network]
---
# BGP Troubleshooting Guide

Use this skill when diagnosing BGP states:
- Idle
- Connect
- Active
- OpenSent
- OpenConfirm
- Established
"""


def test_parse_skill_markdown():
    parsed = parse_skill_markdown(SAMPLE_SKILL_MD)
    assert parsed["name"] == "bgp-troubleshooter"
    assert "BGP peering issues" in parsed["description"]
    assert parsed["license"] == "Apache-2.0"
    assert parsed["compatibility"] == "cisco-ios-xe, arista-eos"
    assert parsed["allowed_tools"] == "run_command, check_ping"
    assert parsed["author"] == "network-team"
    assert parsed["version"] == "2.1.0"
    assert "# BGP Troubleshooting Guide" in parsed["body"]


def test_parse_skill_markdown_no_frontmatter():
    plain = "# Plain Markdown\nJust some content."
    parsed = parse_skill_markdown(plain)
    assert parsed["name"] == ""
    assert parsed["body"] == plain


def test_load_skill_from_local_directory(tmp_path):
    skill_dir = tmp_path / "bgp-troubleshooter"
    skill_dir.mkdir()
    (skill_dir / "SKILL.md").write_text(SAMPLE_SKILL_MD, encoding="utf-8")

    # Add a mock subfolder with auxiliary scripts
    scripts_dir = skill_dir / "scripts"
    scripts_dir.mkdir()
    (scripts_dir / "check_bgp.py").write_text("print('checking bgp')", encoding="utf-8")

    loaded = load_skill_from_local_path(str(skill_dir))
    assert loaded["name"] == "bgp-troubleshooter"
    assert loaded["author"] == "network-team"
    assert loaded["source_dir"] == skill_dir
    assert loaded["file_path"] == (skill_dir / "SKILL.md")


def test_load_skill_from_local_file(tmp_path):
    skill_file = tmp_path / "custom_skill.md"
    skill_file.write_text(SAMPLE_SKILL_MD, encoding="utf-8")

    loaded = load_skill_from_local_path(str(skill_file))
    assert loaded["name"] == "bgp-troubleshooter"
    assert loaded["file_path"] == skill_file


def test_load_skill_from_invalid_path():
    with pytest.raises(FileNotFoundError):
        load_skill_from_local_path("/non/existent/path/for/skill")

    with pytest.raises(ValueError):
        load_skill_from_local_path("")


def test_convert_github_url_to_raw():
    url = "https://github.com/example/repo/blob/main/skills/vpn-audit/SKILL.md"
    expected = "https://raw.githubusercontent.com/example/repo/main/skills/vpn-audit/SKILL.md"
    assert convert_github_url_to_raw(url) == expected

    plain_url = "https://example.com/SKILL.md"
    assert convert_github_url_to_raw(plain_url) == plain_url


def test_download_skill_from_raw_url():
    fake_response = MagicMock()
    fake_response.headers.get.return_value = "text/markdown"
    fake_response.read.return_value = SAMPLE_SKILL_MD.encode("utf-8")
    fake_response.__enter__.return_value = fake_response

    with patch("urllib.request.urlopen", return_value=fake_response):
        result = download_skill_from_url("https://example.com/skills/bgp/SKILL.md")
        assert result["name"] == "bgp-troubleshooter"
        assert result["version"] == "2.1.0"
        assert result["source_dir"] is None


def test_download_skill_from_zip_url(tmp_path):
    # Create an in-memory zip archive containing a skill folder
    zip_bytes_io = io.BytesIO()
    with zipfile.ZipFile(zip_bytes_io, "w") as zf:
        zf.writestr("bgp-skill/SKILL.md", SAMPLE_SKILL_MD)
        zf.writestr("bgp-skill/scripts/helper.py", "print('helper')")

    zip_data = zip_bytes_io.getvalue()

    fake_response = MagicMock()
    fake_response.headers.get.return_value = "application/zip"
    fake_response.read.return_value = zip_data
    fake_response.__enter__.return_value = fake_response

    with patch("urllib.request.urlopen", return_value=fake_response):
        result = download_skill_from_url("https://example.com/skills/bgp.zip")
        assert result["name"] == "bgp-troubleshooter"
        assert result["source_dir"] is not None
        assert (result["source_dir"] / "SKILL.md").exists()
        assert (result["source_dir"] / "scripts" / "helper.py").exists()


def test_save_skill_package(tmp_path):
    target_skills_root = tmp_path / "skills"
    source_dir = tmp_path / "source_skill"
    source_dir.mkdir()
    (source_dir / "SKILL.md").write_text("old text")
    (source_dir / "helper.sh").write_text("#!/bin/bash\necho 123")

    frontmatter = {
        "name": "saved-skill",
        "description": "Saved skill description",
        "metadata": {
            "author": "bob",
            "version": "1.0.0",
            "owner": "bob"
        }
    }
    body = "## Overview\nThis is the saved skill."

    saved_dir = save_skill_package(
        target_skills_dir=target_skills_root,
        skill_name="saved-skill",
        frontmatter_dict=frontmatter,
        markdown_body=body,
        source_dir=source_dir
    )

    assert saved_dir.exists()
    assert (saved_dir / "SKILL.md").exists()
    assert (saved_dir / "helper.sh").exists()

    saved_content = (saved_dir / "SKILL.md").read_text(encoding="utf-8")
    assert "saved-skill" in saved_content
    assert "Saved skill description" in saved_content
    assert "This is the saved skill." in saved_content


def test_load_skill_from_uploaded_file_markdown():
    from utils.skill_importer import load_skill_from_uploaded_file

    mock_file = MagicMock()
    mock_file.name = "bgp-skill.md"
    mock_file.getvalue.return_value = SAMPLE_SKILL_MD.encode("utf-8")

    result = load_skill_from_uploaded_file(mock_file)
    assert result["name"] == "bgp-troubleshooter"
    assert result["author"] == "network-team"
    assert result["source_dir"] is None


def test_load_skill_from_uploaded_file_zip():
    from utils.skill_importer import load_skill_from_uploaded_file

    zip_bytes_io = io.BytesIO()
    with zipfile.ZipFile(zip_bytes_io, "w") as zf:
        zf.writestr("ospf-troubleshooter/SKILL.md", SAMPLE_SKILL_MD)
        zf.writestr("ospf-troubleshooter/scripts/test.sh", "echo test")

    mock_file = MagicMock()
    mock_file.name = "ospf-troubleshooter.zip"
    mock_file.getvalue.return_value = zip_bytes_io.getvalue()

    result = load_skill_from_uploaded_file(mock_file)
    assert result["name"] == "bgp-troubleshooter"
    assert result["source_dir"] is not None
    assert (result["source_dir"] / "SKILL.md").exists()
    assert (result["source_dir"] / "scripts" / "test.sh").exists()

