import json

import pytest

from lifecoach.domains import DomainRegistry


def test_builtin_career_domain_loads():
    registry = DomainRegistry()
    assert registry.get("career").name == "Career"
    assert [d.key for d in registry.all()] == ["career"]


def test_user_domain_added_and_can_override(tmp_path):
    (tmp_path / "fitness.json").write_text(
        json.dumps({"key": "fitness", "name": "Fitness", "review_prompts": ["Did you move?"]})
    )
    (tmp_path / "career.json").write_text(json.dumps({"key": "career", "name": "My Career"}))
    registry = DomainRegistry(tmp_path)
    assert registry.get("fitness").review_prompts == ("Did you move?",)
    assert registry.get("career").name == "My Career"


def test_missing_user_dir_is_ignored(tmp_path):
    assert DomainRegistry(tmp_path / "nope").get("career")


def test_unknown_domain_lists_known_keys():
    with pytest.raises(KeyError, match="Known: career"):
        DomainRegistry().get("money")
