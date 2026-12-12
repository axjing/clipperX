"""Validate skills/clipperx/SKILL.md against the agentskills.io specification."""
from __future__ import annotations

import re
from pathlib import Path

import yaml


REPO_ROOT = Path(__file__).resolve().parents[1]
SKILL_DIR = REPO_ROOT / "skills" / "clipperx"


def _parse_frontmatter(md_text: str) -> tuple[dict, str]:
    assert md_text.startswith("---"), "SKILL.md must start with YAML frontmatter"
    parts = md_text.split("---", 2)
    assert len(parts) == 3, "SKILL.md frontmatter must be closed with ---"
    meta = yaml.safe_load(parts[1])
    return meta, parts[2]


def test_skill_md_frontmatter_spec() -> None:
    skill_md = SKILL_DIR / "SKILL.md"
    assert skill_md.exists()
    meta, body = _parse_frontmatter(skill_md.read_text(encoding="utf-8"))

    name = meta.get("name", "")
    assert name == SKILL_DIR.name == "clipperx"
    assert 1 <= len(name) <= 64
    assert re.match(r"^[a-z0-9]+(?:-[a-z0-9]+)*$", name)

    desc = meta.get("description", "")
    assert isinstance(desc, str) and 1 <= len(desc.strip()) <= 1024

    compat = meta.get("compatibility", "")
    assert len(compat) <= 500
    assert len(body.splitlines()) < 300


def test_referenced_files_exist() -> None:
    text = (SKILL_DIR / "SKILL.md").read_text(encoding="utf-8")
    for ref in re.findall(r"references/[a-zA-Z0-9_.-]+\.md", text):
        assert (SKILL_DIR / ref).is_file(), f"Missing referenced doc: {ref}"
    for scr in re.findall(r"scripts/([a-zA-Z0-9_]+\.py)", text):
        assert (SKILL_DIR / "scripts" / scr).is_file(), f"Missing referenced script: {scr}"
