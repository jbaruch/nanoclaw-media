"""Every script path a SKILL.md runs resolves to a co-shipped script.

Enforces `rules/skill-script-paths.md`: a `/home/node/.claude/skills/tessl__<name>/
scripts/<script>` path names a skill declared in the plugin manifest and a file
at `skills/<name>/scripts/<script>` in this repository.
"""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
MOUNT_PATH = re.compile(
    r"/home/node/\.claude/skills/tessl__([A-Za-z0-9_-]+)/scripts/([^\s`'\"\\)]+)"
)


def _declared_skills() -> set[str]:
    manifest = json.loads((REPO_ROOT / ".tessl-plugin/plugin.json").read_text())
    return {Path(entry).name for entry in manifest["skills"]}


def _references() -> list[tuple[str, str, str]]:
    found = []
    for skill_md in sorted(REPO_ROOT.glob("skills/*/SKILL.md")):
        for name, script in MOUNT_PATH.findall(skill_md.read_text()):
            found.append((skill_md.parent.name, name, script))
    return found


def test_skills_reference_at_least_one_script_path():
    assert _references(), "pattern matched nothing — check MOUNT_PATH against the SKILL.md files"


@pytest.mark.parametrize(("caller", "name", "script"), _references())
def test_script_path_names_a_declared_skill_and_a_co_shipped_script(caller, name, script):
    assert name in _declared_skills(), f"{caller}: tessl__{name} is not a declared skill"
    assert (REPO_ROOT / "skills" / name / "scripts" / script).is_file(), (
        f"{caller}: skills/{name}/scripts/{script} is not in this repository"
    )


def test_the_rule_is_declared_in_the_manifest():
    manifest = json.loads((REPO_ROOT / ".tessl-plugin/plugin.json").read_text())
    assert "rules/skill-script-paths.md" in manifest.get("rules", [])


@pytest.mark.parametrize(
    "name,script", sorted({(name, script) for _, name, script in _references()})
)
def test_each_target_documents_its_stdout_and_exit_codes(name, script):
    """The rule makes each target's docstring its contract (rules/skill-script-paths.md)."""
    source = (REPO_ROOT / "skills" / name / "scripts" / script).read_text()
    doc = (ast.get_docstring(ast.parse(source)) or "").lower()
    assert "stdout" in doc, f"skills/{name}/scripts/{script}: docstring names no stdout shape"
    assert "exit" in doc, f"skills/{name}/scripts/{script}: docstring names no exit codes"


@pytest.mark.parametrize(
    "script,section,shape",
    [
        ("prepare-youtube-comment-message.py", "Default", "{comment_count, message}"),
        (
            "prepare-youtube-comment-message.py",
            "--include-review-candidates",
            "{comment_count, message, review_candidates}",
        ),
        (
            "prepare-youtube-comment-message.py",
            "--prepare-delivery",
            "{id, status, resumed, review_candidates, attempt_id?, attempted_at?, pass_id?}",
        ),
        ("prepare-youtube-comment-message.py", "--prepare-delivery", "null, or {fetch_started_at}"),
        ("youtube_comment_delivery.py", "status", "{digest, cards}"),
        ("youtube_comment_delivery.py", "inspect", "{id, status, args}"),
        ("youtube_comment_delivery.py", "begin", "digest summary with args {text}"),
        (
            "youtube_comment_delivery.py",
            "stage-and-begin",
            "null, a local_only summary, or a card summary with args {text, exact_html, buttons}",
        ),
        ("youtube_comment_delivery.py", "record", "{pass_id, review_candidates}"),
        ("youtube_comment_delivery.py", "resolve", "a summary with the resulting status"),
        ("youtube_comment_delivery.py", "finish", '{status: "finished", fetch_started_at?}'),
    ],
)
def test_youtube_delivery_targets_document_each_success_shape(script, section, shape):
    path = REPO_ROOT / "skills" / "youtube-comment-check" / "scripts" / script
    doc = ast.get_docstring(ast.parse(path.read_text())) or ""
    sections = re.split(r"(?m)^- ", doc)
    assert any(
        part.startswith(f"{section}:") and shape in " ".join(part.split()) for part in sections
    )
