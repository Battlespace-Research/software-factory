"""Prompt templates: the text a role reads, with ``{{name}}`` placeholders the caller fills.

The factory's templates live in ``prompts/``: one per review lens, the document review and the tester brief. A
placeholder is ``{{`` and a name of ASCII letters, digits and ``_`` and ``}}``. ``render`` fills them all in one
pass, so a value that itself looks like a placeholder stays as typed, and it refuses with ``MissingValue`` when
any placeholder has no value: a prompt with a hole in it would send a reviewer off with half a brief.
"""
from __future__ import annotations

import re
from collections.abc import Iterable
from pathlib import Path

from swfactory.config import FULL_ROUNDS

PLACEHOLDER = re.compile(r"\{\{(\w+)\}\}", re.ASCII)


class MissingValue(KeyError):
    """A template has placeholders that were given no value. ``names`` lists every one of them, sorted."""

    def __init__(self, template: Path, names: Iterable[str]) -> None:
        self.template = Path(template)
        self.names = sorted(names)
        super().__init__(*self.names)

    def __str__(self) -> str:
        return f"{self.template.name} needs a value for: {', '.join(self.names)}"


def _read(template: Path) -> str:
    """The template's text (UTF-8, a BOM dropped) with LF line endings."""
    return re.sub(r"\r\n?", "\n", Path(template).read_text(encoding="utf-8-sig"))


def required_placeholders(template: Path) -> set[str]:
    """The names of the ``{{name}}`` placeholders in ``template``."""
    return set(PLACEHOLDER.findall(_read(template)))


def render(template: Path, values: dict[str, str]) -> str:
    """``template`` with each ``{{name}}`` replaced by ``values[name]``.

    Raises ``MissingValue`` naming every placeholder without a value, and ``OSError`` or ``UnicodeDecodeError``
    when the template cannot be read. Values for names the template does not use are ignored.
    """
    text = _read(template)
    missing = set(PLACEHOLDER.findall(text)) - values.keys()
    if missing:
        raise MissingValue(template, missing)
    return PLACEHOLDER.sub(lambda match: values[match.group(1)], text)


# --------------------------------------------------------------------------- the round's type (F24)

ROUND_TYPE = "round_type"  # the placeholder the renderer fills from the round number
ROUND = "round"


def round_type_text(rnd: int, full: bool = False, full_rounds: int | None = None) -> str:
    """What kind of round ``rnd`` is, as the text that fills ``{{round_type}}`` in a review prompt.

    Rounds 1 to ``full_rounds`` (2 by default) review the whole change; every later round is a confirmation round,
    which only checks that the round before's findings are resolved and that their fix brought in no new blocker or
    major (F24). ``full`` makes any round a full review (a merge-gate re-review of the whole change on the updated
    base). Raises ``ValueError`` for a round below 1.
    """
    limit = FULL_ROUNDS if full_rounds is None else full_rounds
    if rnd < 1:
        raise ValueError(f"round {rnd} is not a review round (rounds count from 1)")
    if full or rnd <= limit:
        return (
            f"Round {rnd} is a **full review**: review the whole change against everything this prompt asks you to "
            "look for, and report every problem you find now."
        )
    return (
        f"Round {rnd} is a **confirmation round**: every round after round {limit} only confirms. Look for nothing new "
        "elsewhere. Check two things: that each finding of your earlier review is resolved, and that what changed "
        "to resolve them brought in no new blocker or major. The commit the round before reviewed is on the "
        "`Commit:` line of its panel summary, next to your earlier review (`<task>-r<round before>-panel.md`); a "
        "`git diff` from that commit to the one under review shows the fix.\n\n"
        "- Your verdict is `VERDICT: PASS` when every earlier blocker and major is resolved and the fix brought in "
        "none. A new minor or nit you notice in the fix goes in the Findings table as a minor or nit; it becomes a "
        "follow-up and never makes the verdict CHANGES.\n"
        "- A new blocker or major in the fix is reported as usual, with its failure case.\n"
        "- When the implementer's disposition declined an earlier finding with evidence (a `path:line`, a test, a "
        "decision row), you may repeat that finding only by saying in its Finding cell why that evidence is wrong. "
        "If you cannot, the evidence stands: mark the earlier finding `no longer applies` and do not repeat it."
    )


DOC_ROUND_TYPE = "doc_round_type"  # the same, for a document review


def doc_round_type_text(rnd: int, full_rounds: int | None = None) -> str:
    """What kind of round ``rnd`` of a document review is, as the text that fills ``{{doc_round_type}}``: rounds 1 to
    ``full_rounds`` (2 by default) review the whole document, every later round only confirms (F24)."""
    limit = FULL_ROUNDS if full_rounds is None else full_rounds
    if rnd < 1:
        raise ValueError(f"round {rnd} is not a review round (rounds count from 1)")
    if rnd <= limit:
        return (
            f"Round {rnd} is a **full review**: review the whole document against everything this prompt asks you to "
            "look for, and report every problem you find now."
        )
    return (
        f"Round {rnd} is a **confirmation round**: every round after round {limit} only confirms. Look for nothing new "
        "elsewhere in the document. Check two things: that each finding of your earlier review is resolved in this "
        "revision, and that the text changed to resolve them brought in no new blocker or major. The author's answer "
        "to each finding is in the disposition file next to your earlier review.\n\n"
        "- Your verdict is `VERDICT: PASS` when every earlier blocker and major is resolved and the changes brought in "
        "none. A new minor or nit you notice in the changed text goes in the Findings table as a minor or nit and "
        "never makes the verdict CHANGES.\n"
        "- A new blocker or major in the changed text is reported as usual, with its failure case.\n"
        "- When the author declined an earlier finding with evidence (a decision row, a section, the spec), you may "
        "repeat that finding only by saying in its Finding cell why that evidence is wrong. If you cannot, the "
        "evidence stands: mark the earlier finding `no longer applies` and do not repeat it."
    )
