"""
skill_importer.py
-----------------
Utilities for importing skills from local directories or downloading them from URLs
(raw markdown / SKILL.md, GitHub links, and ZIP archives) adhering to AgentSkills.io specification.
"""

from __future__ import annotations

import io
import json
import logging
import os
import shutil
import tempfile
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional, Tuple, Union
import yaml

logger = logging.getLogger("skill_importer")


def parse_skill_markdown(content: str) -> Dict[str, Any]:
    """
    Parse a SKILL.md content string into frontmatter dict and markdown body.
    Returns:
        dict with keys:
            - "name": str
            - "description": str
            - "license": str
            - "compatibility": str
            - "allowed_tools": str
            - "author": str
            - "version": str
            - "metadata": dict
            - "body": str
            - "raw_frontmatter": dict
    """
    frontmatter: Dict[str, Any] = {}
    markdown_body = content

    if content.startswith("---\n") or content.startswith("---\r\n"):
        parts = content.split("---", 2)
        if len(parts) >= 3:
            try:
                frontmatter = yaml.safe_load(parts[1]) or {}
                markdown_body = parts[2].lstrip("\r\n")
            except Exception as e:
                logger.warning(f"Error parsing frontmatter YAML: {e}")
                markdown_body = content

    meta = frontmatter.get("metadata", {})
    if not isinstance(meta, dict):
        meta = {}

    return {
        "name": str(frontmatter.get("name", "") or "").strip(),
        "description": str(frontmatter.get("description", "") or "").strip(),
        "license": str(frontmatter.get("license", "") or "").strip(),
        "compatibility": str(frontmatter.get("compatibility", "") or "").strip(),
        "allowed_tools": str(frontmatter.get("allowed-tools", "") or "").strip(),
        "author": str(meta.get("author", "") or "").strip(),
        "version": str(meta.get("version", "1.0.0") or "1.0.0").strip(),
        "metadata": meta,
        "body": markdown_body,
        "raw_frontmatter": frontmatter,
    }


def load_skill_from_local_path(path_str: str) -> Dict[str, Any]:
    """
    Loads and parses a skill from a local filesystem path (either a folder containing SKILL.md
    or a direct path to a SKILL.md / markdown file).

    Returns dict containing parsed fields plus:
        - "source_dir": Path or None (if folder contains auxiliary files)
        - "file_path": Path
    """
    if not path_str or not path_str.strip():
        raise ValueError("Please provide a valid local directory or file path.")

    expanded = os.path.expanduser(path_str.strip())
    path = Path(expanded).resolve()

    if not path.exists():
        raise FileNotFoundError(f"Path does not exist: {path_str}")

    target_file = None
    source_dir = None

    if path.is_file():
        target_file = path
        source_dir = path.parent
    elif path.is_dir():
        # Look for SKILL.md (case-insensitive) or any .md
        skill_md = path / "SKILL.md"
        if skill_md.exists() and skill_md.is_file():
            target_file = skill_md
        else:
            candidates = list(path.glob("*.md"))
            if candidates:
                # Prefer one named skill or the first .md
                skill_candidates = [c for c in candidates if "skill" in c.name.lower()]
                target_file = skill_candidates[0] if skill_candidates else candidates[0]
            else:
                raise FileNotFoundError(f"No SKILL.md or markdown file found in directory: {path}")
        source_dir = path

    if not target_file or not target_file.exists():
        raise FileNotFoundError(f"Could not locate skill markdown file at: {path}")

    content = target_file.read_text(encoding="utf-8", errors="replace")
    parsed = parse_skill_markdown(content)

    # Fallback to directory name if name not specified in frontmatter
    if not parsed["name"]:
        if source_dir and source_dir.name:
            parsed["name"] = source_dir.name
        else:
            parsed["name"] = target_file.stem

    parsed["source_dir"] = source_dir
    parsed["file_path"] = target_file
    return parsed


def convert_github_url_to_raw(url: str) -> str:
    """
    Converts standard GitHub web URLs to raw download URLs if applicable.
    e.g. https://github.com/owner/repo/blob/main/skills/foo/SKILL.md -> https://raw.githubusercontent.com/owner/repo/main/skills/foo/SKILL.md
    """
    url = url.strip()
    if "github.com/" in url and "/blob/" in url:
        raw_url = url.replace("github.com/", "raw.githubusercontent.com/").replace("/blob/", "/")
        return raw_url
    return url


def download_skill_from_url(url: str, timeout: int = 15) -> Dict[str, Any]:
    """
    Downloads skill content from a URL.
    Supports:
      1. Direct raw markdown / SKILL.md URL (HTTP/HTTPS)
      2. GitHub blob URL (auto-converted to raw)
      3. ZIP archive URL (.zip) containing a SKILL.md and optional assets

    Returns dict containing parsed fields plus:
        - "source_dir": Path or None (temporary directory containing extracted files if archive)
        - "original_url": str
    """
    if not url or not url.strip():
        raise ValueError("Please provide a valid URL.")

    url = url.strip()
    download_url = convert_github_url_to_raw(url)

    req = urllib.request.Request(
        download_url,
        headers={"User-Agent": "Mozilla/5.0 (Workerxy-Skill-Importer)"}
    )

    try:
        with urllib.request.urlopen(req, timeout=timeout) as response:
            content_type = response.headers.get("Content-Type", "").lower()
            data = response.read()
    except Exception as e:
        raise ConnectionError(f"Failed to fetch content from URL '{download_url}': {e}")

    # Check if content is a ZIP archive
    is_zip = False
    if download_url.endswith(".zip") or "application/zip" in content_type:
        is_zip = True
    elif len(data) >= 4 and data[:4] == b"PK\x03\x04":
        is_zip = True

    if is_zip:
        try:
            zip_buffer = io.BytesIO(data)
            temp_dir = Path(tempfile.mkdtemp(prefix="workerxy_skill_import_"))
            with zipfile.ZipFile(zip_buffer) as zf:
                zf.extractall(temp_dir)

            # Find SKILL.md in the extracted folder
            skill_files = list(temp_dir.rglob("SKILL.md"))
            if not skill_files:
                skill_files = list(temp_dir.rglob("*.md"))

            if not skill_files:
                raise FileNotFoundError("The downloaded ZIP archive does not contain a SKILL.md or .md file.")

            target_file = skill_files[0]
            content = target_file.read_text(encoding="utf-8", errors="replace")
            parsed = parse_skill_markdown(content)
            parsed["source_dir"] = target_file.parent
            parsed["original_url"] = url
            return parsed
        except Exception as e:
            raise ValueError(f"Failed to process ZIP archive: {e}")

    # Plain text / Markdown content
    try:
        text_content = data.decode("utf-8", errors="replace")
    except Exception as e:
        raise ValueError(f"Could not decode fetched content as text: {e}")

    parsed = parse_skill_markdown(text_content)
    parsed["source_dir"] = None
    parsed["original_url"] = url
    return parsed


def load_skill_from_uploaded_file(uploaded_file: Any) -> Dict[str, Any]:
    """
    Loads and parses a skill from a Streamlit UploadedFile or file-like object
    uploaded from the user's local machine. Supports .md, .txt, and .zip archives.
    """
    if uploaded_file is None:
        raise ValueError("No file uploaded.")

    file_name = getattr(uploaded_file, "name", "uploaded_skill.md")

    if hasattr(uploaded_file, "getvalue"):
        data = uploaded_file.getvalue()
    elif hasattr(uploaded_file, "read"):
        data = uploaded_file.read()
    else:
        raise ValueError("Unsupported uploaded file object.")

    # Check if ZIP archive
    is_zip = file_name.lower().endswith(".zip") or (len(data) >= 4 and data[:4] == b"PK\x03\x04")

    if is_zip:
        try:
            zip_buffer = io.BytesIO(data)
            temp_dir = Path(tempfile.mkdtemp(prefix="workerxy_skill_upload_"))
            with zipfile.ZipFile(zip_buffer) as zf:
                zf.extractall(temp_dir)

            skill_files = list(temp_dir.rglob("SKILL.md"))
            if not skill_files:
                skill_files = list(temp_dir.rglob("*.md"))

            if not skill_files:
                raise FileNotFoundError("The uploaded ZIP archive does not contain a SKILL.md or .md file.")

            target_file = skill_files[0]
            content = target_file.read_text(encoding="utf-8", errors="replace")
            parsed = parse_skill_markdown(content)
            if not parsed["name"]:
                parsed["name"] = target_file.parent.name if target_file.parent != temp_dir else Path(file_name).stem
            parsed["source_dir"] = target_file.parent
            parsed["original_source"] = file_name
            return parsed
        except Exception as e:
            raise ValueError(f"Failed to process uploaded ZIP archive: {e}")

    # Text / Markdown file
    try:
        content = data.decode("utf-8", errors="replace")
    except Exception as e:
        raise ValueError(f"Could not decode uploaded file as UTF-8 text: {e}")

    parsed = parse_skill_markdown(content)
    if not parsed["name"]:
        parsed["name"] = Path(file_name).stem
    parsed["source_dir"] = None
    parsed["original_source"] = file_name
    return parsed


def save_skill_package(
    target_skills_dir: Path,
    skill_name: str,
    frontmatter_dict: Dict[str, Any],
    markdown_body: str,
    source_dir: Optional[Path] = None,
) -> Path:
    """
    Saves the skill to target_skills_dir / skill_name.
    Reconstructs the SKILL.md file with standard YAML frontmatter and copies
    any auxiliary files/directories from source_dir if present.
    """
    if not skill_name or not skill_name.strip():
        raise ValueError("Skill name cannot be empty.")

    clean_name = skill_name.strip()
    skill_dir = target_skills_dir / clean_name
    skill_dir.mkdir(parents=True, exist_ok=True)

    # If source_dir is provided and differs from skill_dir, copy auxiliary files/folders
    if source_dir and source_dir.exists() and source_dir.resolve() != skill_dir.resolve():
        for item in source_dir.iterdir():
            if item.name.upper() == "SKILL.MD" or item.name == ".git":
                continue
            dest = skill_dir / item.name
            try:
                if item.is_dir():
                    shutil.copytree(item, dest, dirs_exist_ok=True)
                else:
                    shutil.copy2(item, dest)
            except Exception as e:
                logger.warning(f"Could not copy auxiliary file {item.name}: {e}")

    # Format YAML frontmatter
    yaml_str = yaml.dump(frontmatter_dict, sort_keys=False)
    final_content = f"---\n{yaml_str}---\n{markdown_body}"

    skill_file = skill_dir / "SKILL.md"
    with open(skill_file, "w", encoding="utf-8") as f:
        f.write(final_content)

    return skill_dir
