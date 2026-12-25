import pytest

from app import skill_loader
from app.skill_loader import load_skill

SKILL_NAMES = ("investigation", "investigation-output", "reporting")


@pytest.mark.parametrize("name", SKILL_NAMES)
def test_every_shipped_skill_loads_without_frontmatter(name):
    body = load_skill(name)
    assert body
    assert not body.startswith("---")
    assert "description:" not in body


def test_bodies_start_with_the_expected_heading():
    assert load_skill("investigation").startswith("# Investigate one claim")
    assert load_skill("investigation-output").startswith("# Output format")
    assert load_skill("reporting").startswith("# Write the report narrative")


def test_missing_skill_raises():
    with pytest.raises(FileNotFoundError):
        load_skill("no-such-skill")


@pytest.mark.parametrize("bad", ["../config", "Investigation", "a/b", ""])
def test_invalid_skill_name_is_rejected(bad):
    with pytest.raises(ValueError):
        load_skill(bad)


@pytest.fixture
def skills_dir(tmp_path, monkeypatch):
    monkeypatch.setattr(skill_loader, "SKILLS_DIR", tmp_path)
    return tmp_path


def _write(root, name, text):
    folder = root / name
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(text, encoding="utf-8")


def test_valid_custom_skill_returns_body(skills_dir):
    _write(skills_dir, "demo", "---\nname: demo\ndescription: A demo.\n---\n# Body\n\nText here.\n")
    assert load_skill("demo") == "# Body\n\nText here."


def test_missing_description_raises(skills_dir):
    _write(skills_dir, "demo", "---\nname: demo\n---\n# Body\n")
    with pytest.raises(ValueError, match="description"):
        load_skill("demo")


def test_no_frontmatter_raises(skills_dir):
    _write(skills_dir, "demo", "# Body only\n")
    with pytest.raises(ValueError, match="frontmatter"):
        load_skill("demo")


def test_name_must_match_folder(skills_dir):
    _write(skills_dir, "demo", "---\nname: other\ndescription: A demo.\n---\n# Body\n")
    with pytest.raises(ValueError, match="declares name"):
        load_skill("demo")


def test_empty_body_raises(skills_dir):
    _write(skills_dir, "demo", "---\nname: demo\ndescription: A demo.\n---\n\n")
    with pytest.raises(ValueError, match="empty body"):
        load_skill("demo")
