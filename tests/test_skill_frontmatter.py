"""Every published skill must load with its declared name and cadence precheck."""

from pathlib import Path

import pytest
import yaml

SKILLS = Path(__file__).resolve().parents[1] / "skills"


@pytest.mark.parametrize("skill", sorted(SKILLS.glob("*/SKILL.md")), ids=lambda p: p.parent.name)
def test_skill_metadata(skill: Path) -> None:
    opening, frontmatter, _ = skill.read_text(encoding="utf-8").split("---", 2)
    assert opening == ""
    metadata = yaml.safe_load(frontmatter)
    assert metadata["name"] == skill.parent.name
    if "cadence" in metadata:
        assert (skill.parent / metadata["script"]).is_file()
