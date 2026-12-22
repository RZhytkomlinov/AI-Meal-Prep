"""The documentation's own checks.

Narrow on purpose: these test the two things about prose that a machine can
know are wrong - a link that points nowhere, and a count that contradicts the
suite it describes. Everything else about a document is a judgement.

They exist because the README rotted invisibly for four merged pull requests,
claiming "Phases 0-2 of 5", a React client that had been deleted and two
`xfail` tests that had been passing for weeks. Nothing in a diff pointed at
it, which is the whole problem: a claim in the README is only wrong relative
to a fact somewhere else.
"""

from __future__ import annotations

import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent.parent
LINK = re.compile(r"\[([^\]]+)\]\(([^)\s]+)\)")


def documents() -> list[pathlib.Path]:
    return [
        ROOT / "README.md",
        ROOT / "CLAUDE.md",
        *sorted((ROOT / "docs").rglob("*.md")),
    ]


@pytest.mark.parametrize("document", documents(), ids=lambda p: p.name)
def test_every_relative_link_resolves(document: pathlib.Path):
    """A moved file leaves a link behind, and nobody clicks their own README."""
    broken = []
    for text, target in LINK.findall(document.read_text(encoding="utf-8")):
        if target.startswith(("http://", "https://", "#", "mailto:")):
            continue
        path, _, _anchor = target.partition("#")
        if path and not (document.parent / path).resolve().exists():
            broken.append(f"[{text}]({target})")
    assert not broken, f"{document.name} links to files that do not exist: {broken}"


def test_the_adr_index_lists_every_adr():
    """An ADR nobody can find from the index is an ADR nobody reads."""
    adrs = {p.name for p in (ROOT / "docs" / "adr").glob("0*.md")}
    index = (ROOT / "docs" / "adr" / "README.md").read_text(encoding="utf-8")
    missing = sorted(name for name in adrs if name not in index)
    assert not missing, f"docs/adr/README.md does not list: {missing}"


def test_the_readme_and_claude_md_agree_on_the_test_count():
    """Both quote it, and a count is the first thing to go stale.

    The number itself is not asserted against the live suite - collecting it
    from inside a test is circular, and a count that is one out is not a
    defect. What is checked is that the two files do not disagree, which is
    the state that makes a reader distrust both.
    """
    pattern = re.compile(r"(\d{3,4}) (?:tests|passed|passing)")
    readme = set(pattern.findall((ROOT / "README.md").read_text(encoding="utf-8")))
    claude = set(pattern.findall((ROOT / "CLAUDE.md").read_text(encoding="utf-8")))
    assert readme and claude, "neither file quotes a test count any more"
    assert readme == claude, (
        f"README.md says {sorted(readme)} tests and CLAUDE.md says {sorted(claude)}"
    )
