"""Loads runtime skills from skills/<name>/SKILL.md and returns the body for the system prompt.
These are our own runtime skills, not Claude Code's .claude/skills/ folder.
"""
from __future__ import annotations

import re
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parent.parent
SKILLS_DIR = ROOT / "skills"

_NAME_RE = re.compile(r"^[a-z0-9-]+$")
_FRONTMATTER_RE = re.compile(r"\A---\r?\n(.*?)\r?\n---\r?\n?(.*)\Z", re.DOTALL)


def load_skill(name: str) -> str:
    """Return the Markdown body of skills/<name>/SKILL.md, without the frontmatter.

    Raises FileNotFoundError if the file is missing, ValueError if it is invalid.
    """
    if not _NAME_RE.match(name):
        raise ValueError(f"Invalid skill name '{name}'")
    path = SKILLS_DIR / name / "SKILL.md"
    if not path.is_file():
        raise FileNotFoundError(f"Skill '{name}' not found at {path}")

    text = path.read_text(encoding="utf-8")
    match = _FRONTMATTER_RE.match(text)
    if not match:
        raise ValueError(f"Skill '{name}' has no YAML frontmatter")

    meta = yaml.safe_load(match.group(1))
    if not isinstance(meta, dict):
        raise ValueError(f"Skill '{name}' frontmatter must be a mapping")
    for key in ("name", "description"):
        value = meta.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ValueError(f"Skill '{name}' frontmatter needs a non-empty '{key}'")
    if meta["name"] != name:
        raise ValueError(f"Skill folder '{name}' declares name '{meta['name']}'")

    body = match.group(2).strip()
    if not body:
        raise ValueError(f"Skill '{name}' has an empty body")
    return body
