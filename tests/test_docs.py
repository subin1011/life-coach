"""Keep the setup docs honest: real settings names and working relative links."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from lifecoach.settings import Settings

ROOT = Path(__file__).resolve().parent.parent
DOCS = [ROOT / "docs" / "CLIENT_SETUP.md", ROOT / "docs" / "DEPLOYMENT.md"]
ENV_VAR = re.compile(r"LIFECOACH_[A-Z0-9_]+\b(?!\*)")
LINK = re.compile(r"\]\(([^)#\s]+)(?:#[^)]*)?\)")


def _known_variables() -> set[str]:
    fields = {f"LIFECOACH_{name.upper()}" for name in Settings.model_fields}
    example = (ROOT / ".env.example").read_text()
    return fields | set(ENV_VAR.findall(example))


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_documented_variables_exist(doc: Path) -> None:
    names = {n for n in ENV_VAR.findall(doc.read_text()) if not n.endswith("_")}
    assert names - _known_variables() == set()


@pytest.mark.parametrize("doc", DOCS + [ROOT / "README.md"], ids=lambda p: p.name)
def test_relative_links_resolve(doc: Path) -> None:
    for target in LINK.findall(doc.read_text()):
        if target.startswith(("http://", "https://", "mailto:")):
            continue
        assert (doc.parent / target).exists(), target
