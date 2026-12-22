"""The prompt registry, and the one thing it is for.

A version is only worth having if it cannot silently stop describing the
text. ``test_every_prompt_text_is_pinned_to_its_version`` holds a digest of
each template beside its version, so editing a prompt without bumping it
fails here - which is the whole mechanism. When a bump is deliberate, update
both numbers in the same commit; the failure message prints the digest to
paste in.
"""

from __future__ import annotations

import hashlib
import pathlib
import re

import pytest

from prompts import ALL, CLARIFY, EXTRACTION, PLANNER, REGISTRY, ROUTER, Prompt, versions

# name -> (version, sha256 of the template)
PINNED = {
    "clarify": ("2026-12-22.1", "f88f594d0559c92485613e4d68a0d4db"),
    "extraction": ("2026-12-22.1", "fe3fa9138426dd26a5b60d1a89683a7c"),
    "planner": ("2026-12-22.1", "594cde93ff3a6226dd8562e7118f5de4"),
    "router": ("2026-12-22.1", "2f5c91329bbb67d123e00304ecf3a6f3"),
    "swap_task": ("2026-12-22.1", "e22f3958bf8327690badcffb6270cc85"),
}


def digest(prompt: Prompt) -> str:
    return hashlib.sha256(prompt.template.encode("utf-8")).hexdigest()[:32]


def test_every_prompt_text_is_pinned_to_its_version():
    """A prompt edited without a version bump fails here.

    This is the registry's reason to exist. The eval report and every trace
    carry these versions, so a prompt that changes underneath one is a number
    attributed to text that no longer exists.
    """
    actual = {prompt.name: (prompt.version, digest(prompt)) for prompt in ALL}
    assert actual == PINNED, (
        "A prompt's text or version changed. If the edit is deliberate, bump "
        "the version and update PINNED in the same commit:\n"
        + "\n".join(f'    "{name}": ("{v}", "{d}"),' for name, (v, d) in sorted(actual.items()))
    )


def test_a_prompt_refuses_to_format_with_a_field_missing():
    """Better here than as a KeyError inside a node, where it reads as a
    model failure rather than a typo."""
    with pytest.raises(KeyError) as excinfo:
        PLANNER.format(allergies="peanut")
    message = str(excinfo.value)
    assert "pantry" in message and "preferences" in message


def test_the_fields_are_read_off_the_template():
    assert PLANNER.fields == {"allergies", "preferences", "pantry", "memory", "feedback_block"}
    assert ROUTER.fields == {"request_text"}
    assert CLARIFY.fields == {"request_text", "allergies", "preferences"}
    assert EXTRACTION.fields == {"title", "ingredients", "steps"}


def test_versions_are_unique_per_name_and_well_formed():
    assert len(REGISTRY) == len(ALL), "two prompts share a name"
    for name, version in versions().items():
        assert re.fullmatch(r"\d{4}-\d{2}-\d{2}\.\d+", version), f"{name} has version {version!r}"


def test_no_node_still_carries_a_prompt_of_its_own():
    """The registry is only a registry if nothing bypasses it.

    A prompt added back into a node would not appear in a trace or an eval
    report, which is exactly the state this package was created to end.
    """
    root = pathlib.Path(__file__).resolve().parent.parent
    offenders = []
    for path in [*(root / "agent" / "nodes").glob("*.py"), root / "rags" / "extraction.py"]:
        text = path.read_text(encoding="utf-8")
        # A triple-quoted assignment to a module-level name that looks like a
        # prompt: the shape every one of these used to have.
        if re.search(r"^_?[A-Z_]*PROMPT[A-Z_]* = \"\"\"", text, re.MULTILINE):
            offenders.append(path.name)
    assert not offenders, f"these still define a prompt inline: {offenders}"


def test_the_planner_still_states_the_hard_constraint():
    """The guard is what makes a plan safe, but the prompt is what keeps the
    guard from having to reject three plans in a row - see the note on
    PLANNER. If this text loses the allergy block, the eval's mean attempt
    count is the thing that moves, not its violation rate."""
    assert "{allergies}" in PLANNER.template
    assert "HARD CONSTRAINTS" in PLANNER.template
    assert "deterministic checker" in PLANNER.template
