"""Guardrails for agent instructions, skill links, and stale frontend builds."""

from __future__ import annotations

import os
import re
from pathlib import Path

import pytest

from tests.core.test_release_guide_links import _broken_links, _links
from tests.support.frontend_dist import check_frontend_dist_fresh

_ROOT = Path(__file__).resolve().parents[2]
_FRONTMATTER = re.compile(r"^---\n(.*?)\n---\n", re.DOTALL)
_MAX_ROOT_AGENTS_LINES = 80
_MAX_MODEL_INVOKED_SKILLS = 10

_AGENT_DOCS = sorted(
    path
    for path in (
        _ROOT / "AGENTS.md",
        _ROOT / "website" / "AGENTS.md",
        _ROOT / "tests" / "AGENTS.md",
        *(_ROOT / ".agents" / "skills").glob("*/SKILL.md"),
    )
    if path.is_file()
)


@pytest.mark.parametrize(
    "doc", _AGENT_DOCS, ids=lambda path: str(path.relative_to(_ROOT))
)
def test_agent_doc_and_skill_links_resolve(doc: Path) -> None:
    broken = _broken_links(doc, _links(doc))
    assert not broken, f"Broken links in {doc.relative_to(_ROOT)}: {broken}"


def test_root_agents_md_stays_compact() -> None:
    lines = (_ROOT / "AGENTS.md").read_text(encoding="utf-8").splitlines()
    assert len(lines) <= _MAX_ROOT_AGENTS_LINES, (
        f"AGENTS.md has {len(lines)} lines (limit {_MAX_ROOT_AGENTS_LINES}); "
        "push details behind pointers or directory-scoped AGENTS.md files."
    )


def test_skills_frontmatter_and_model_invocation_budget() -> None:
    skills_dir = _ROOT / ".agents" / "skills"
    skill_files = sorted(skills_dir.glob("*/SKILL.md"))
    assert skill_files, "Expected repo skills under .agents/skills/"

    model_invoked: list[str] = []
    for skill_file in skill_files:
        text = skill_file.read_text(encoding="utf-8")
        match = _FRONTMATTER.match(text)
        assert match is not None, f"Missing YAML frontmatter in {skill_file}"
        frontmatter = match.group(1)
        assert re.search(r"^name:\s*\S+", frontmatter, re.MULTILINE), (
            f"Missing name in {skill_file}"
        )
        assert re.search(r"^description:\s*\S+", frontmatter, re.MULTILINE), (
            f"Missing description in {skill_file}"
        )
        if not re.search(
            r"^disable-model-invocation:\s*true\s*$", frontmatter, re.MULTILINE
        ):
            model_invoked.append(skill_file.parent.name)

    assert len(model_invoked) <= _MAX_MODEL_INVOKED_SKILLS, (
        f"{len(model_invoked)} model-invoked skills exceed budget "
        f"({_MAX_MODEL_INVOKED_SKILLS}): {model_invoked}"
    )


def test_frontend_dist_guard_flags_missing_and_stale(tmp_path: Path) -> None:
    src_file = tmp_path / "website" / "src" / "app.tsx"
    src_file.parent.mkdir(parents=True)
    src_file.write_text("export const x = 1;\n", encoding="utf-8")

    missing = check_frontend_dist_fresh(tmp_path, env={})
    assert missing is not None and "missing" in missing

    dist_index = tmp_path / "website" / "dist" / "index.html"
    dist_index.parent.mkdir(parents=True)
    dist_index.write_text("<html></html>\n", encoding="utf-8")
    os.utime(dist_index, (1000, 1000))
    os.utime(src_file, (2000, 2000))

    stale = check_frontend_dist_fresh(tmp_path, env={})
    assert stale is not None and "stale" in stale
    assert (
        check_frontend_dist_fresh(tmp_path, env={"TGDRIVE_ALLOW_STALE_DIST": "1"})
        is None
    )

    os.utime(dist_index, (3000, 3000))
    assert check_frontend_dist_fresh(tmp_path, env={}) is None
