"""The review panel: combine each lens's review of a task round into one verdict, and record it.

Rules (design section 9.3): the round ends only when every lens has reported, so a lens with no file or an
unparseable one makes the panel INCOMPLETE. Every maintainability finding is a follow-up, whatever its severity;
blocker and major findings from any other lens block. The panel says CHANGES when something blocks or a lens
other than maintainability says CHANGES, and PASS otherwise. Nothing here can turn missing or garbled reviewer
output into a PASS.

From round 2 a lens whose latest earlier review passed (it was readable, its verdict PASS and it held no blocker or
major; for maintainability, readable) is **carried**: it does not run again and its pass stands (F22). Measured on 150
rounds, a lens that passed blocked again once in 51 later blockers. ``fresh`` (a merge-gate re-review) runs every lens.

Before that, ``REVIEW.md``'s ``when`` rules (F26) take out the lenses that do not run on this task at all: a lens
for a security surface the task does not touch, a lens for the item's last task on an earlier one, a lens for a
change bigger than the task's. ``rule_lenses`` applies them; ``code_lines`` measures the change they count.
"""
from __future__ import annotations

import fnmatch
import os
import re
from dataclasses import dataclass, field
from pathlib import Path

from swfactory.gitutil import run_git
from swfactory.paths import is_test_or_document
from swfactory.reviewmd import RULE_LAST_TASK, RULE_SURFACE, LensRule
from swfactory.verdict import (
    BLOCKING_SEVERITIES,
    DEFAULT_NIT_CAP,
    Finding,
    Review,
    ReviewFormatError,
    panel_path,
    read_review_file,
    review_path,
)

MAINTAINABILITY = "maintainability"
PANEL_VERDICTS = ("PASS", "CHANGES", "INCOMPLETE")

__all__ = [
    "Finding",
    "MAINTAINABILITY",
    "PanelResult",
    "code_lines",
    "combine",
    "latest_passing_commit",
    "latest_reviewed_commit",
    "format_target_commits",
    "lenses_to_run",
    "parse_target_commits",
    "rule_lenses",
    "render_panel_summary",
    "review_path",
    "write_panel_summary",
]


@dataclass
class PanelResult:
    verdict: str  # PASS, CHANGES or INCOMPLETE
    blocking: list[tuple[str, Finding]]  # (lens, finding): blocker and major findings of the lenses that can block
    follow_ups: list[tuple[str, Finding]]  # (lens, finding): every maintainability finding
    missing: list[str]  # lenses with no review file
    invalid: dict[str, str]  # lens -> why its review file could not be read
    commit: str  # the commit that was reviewed
    warnings: list[str] = field(default_factory=list)  # "<lens>: ..." things a person should look at
    carried: dict[str, int] = field(default_factory=dict)  # lens -> the round whose pass it carries (F22)
    not_run: dict[str, str] = field(default_factory=dict)  # lens -> why its when rule keeps it off this task (F26)


# --------------------------------------------------------------------------- when a lens runs (F26)

def code_lines(repo: Path, start: str, end: str, left_out: list[str] = ()) -> int:
    """Lines added plus deleted between ``start`` and ``end`` in code: tests, documents, binary files and paths
    matching a ``left_out`` glob (generated files, ``REVIEW.md``'s ``ignore``) are not counted."""
    numstat = run_git(repo, "diff", "--numstat", "-z", "-M", start, end)
    fields = numstat.split("\0")
    total, index = 0, 0
    while index < len(fields):
        record = fields[index]
        index += 1
        if not record:
            continue
        added, deleted, path = record.split("\t", 2)
        if not path:  # a rename: the old and the new path follow
            path = fields[index + 1]
            index += 2
        if added == "-" or is_test_or_document(path) or any(fnmatch.fnmatchcase(path, glob) for glob in left_out):
            continue
        total += int(added) + int(deleted)
    return total


def rule_lenses(
    lenses: list[str],
    rules: dict[str, LensRule],
    surface: bool = False,
    last_task: bool = False,
    lines: int | None = None,
) -> tuple[list[str], dict[str, str], list[str]]:
    """The lenses whose ``when`` rule lets them review this task, those it keeps off (lens -> why), and the lenses
    that review the whole item's change (a ``last-task`` lens on the last task). ``surface`` says the task touches
    a security surface, ``last_task`` that it is the item's (or the Epic milestone's) last task, and ``lines`` how
    many lines of code it changes; a ``code-lines`` rule without ``lines`` raises ``ValueError``."""
    run, off, whole = [], {}, []
    for lens in dict.fromkeys(lenses):
        rule = rules.get(lens)
        if rule is None:
            run.append(lens)
        elif rule.kind == RULE_SURFACE:
            if surface:
                run.append(lens)
            else:
                off[lens] = "surface: the task touches no security surface"
        elif rule.kind == RULE_LAST_TASK:
            if last_task:
                run.append(lens)
                whole.append(lens)
            else:
                off[lens] = "last-task: it reviews the item's (or milestone's) last task"
        else:
            if lines is None:
                raise ValueError(f"lens {lens} runs only above {rule.threshold} lines of code: give the change's start")
            if lines > rule.threshold:
                run.append(lens)
            else:
                off[lens] = f"{rule}: the change has {lines} lines of code"
    return run, off, whole


def _carried_from(work_dir: Path, task: str, rnd: int, lens: str, nit_cap: int) -> int | None:
    """The earlier round whose pass ``lens`` carries into round ``rnd``, or None when it must run again: its latest
    review before ``rnd`` must be readable, say PASS and hold no blocker or major (for maintainability, whose
    findings never block, readable is enough)."""
    for earlier in range(rnd - 1, 0, -1):
        path = review_path(work_dir, task, earlier, lens)
        if not path.exists():
            continue
        try:
            review = read_review_file(path, lens, nit_cap)
        except (ReviewFormatError, OSError):
            return None
        if lens == MAINTAINABILITY:
            return earlier
        blocks = review.verdict == "CHANGES" or any(f.severity in BLOCKING_SEVERITIES for f in review.findings)
        return None if blocks else earlier
    return None


def lenses_to_run(
    work_dir: Path, task: str, rnd: int, lenses: list[str], fresh: bool = False, nit_cap: int = DEFAULT_NIT_CAP
) -> tuple[list[str], dict[str, int]]:
    """The lenses that review ``task`` in round ``rnd``, and those whose earlier pass carries (lens -> round).
    Round 1 and a ``fresh`` round run every lens, and so does a round in which none would run: every lens passed
    the round before, so this round reviews a change made after a passing panel (a fix after a failed tester try)."""
    lenses = list(dict.fromkeys(lenses))
    if rnd <= 1 or fresh:
        return lenses, {}
    run, carried = [], {}
    for lens in lenses:
        if review_path(work_dir, task, rnd, lens).exists():
            run.append(lens)  # it ran this round anyway: its review counts
            continue
        earlier = _carried_from(work_dir, task, rnd, lens, nit_cap)
        if earlier is None:
            run.append(lens)
        else:
            carried[lens] = earlier
    if not run:
        return lenses, {}
    return run, carried


def combine(
    work_dir: Path,
    task: str,
    rnd: int,
    lenses: list[str],
    commit: str,
    nit_cap: int = DEFAULT_NIT_CAP,
    fresh: bool = False,
    not_run: dict[str, str] | None = None,
) -> PanelResult:
    """Read each lens's review of ``task`` round ``rnd`` under ``work_dir`` and combine them.

    ``nit_cap`` is the project's cap on nits per review (a longer list only produces a warning). From round 2 a lens
    whose earlier pass carries (``lenses_to_run``) needs no review this round; ``fresh`` makes every lens report.
    ``lenses`` are those the ``when`` rules let run (``rule_lenses``); ``not_run`` names the others, for the summary.
    """
    lenses = list(dict.fromkeys(lenses))
    if not lenses:
        raise ValueError("the panel needs at least one lens; a panel of none would pass everything")
    lenses, carried = lenses_to_run(work_dir, task, rnd, lenses, fresh, nit_cap)

    reviews: dict[str, Review] = {}
    missing: list[str] = []
    invalid: dict[str, str] = {}
    for lens in lenses:
        path = review_path(work_dir, task, rnd, lens)
        try:
            reviews[lens] = read_review_file(path, lens, nit_cap)
        except FileNotFoundError:
            missing.append(lens)
        except ReviewFormatError as err:
            invalid[lens] = f"{path.name}: {err}"
        except OSError as err:
            invalid[lens] = f"{path.name}: cannot be read: {err}"

    blocking: list[tuple[str, Finding]] = []
    follow_ups: list[tuple[str, Finding]] = []
    warnings: list[str] = []
    says_changes = False
    for lens in lenses:
        review = reviews.get(lens)
        if review is None:
            continue
        warnings.extend(f"{lens}: {warning}" for warning in review.warnings)
        if review.verdict == "CHANGES" and not any(f.severity in BLOCKING_SEVERITIES for f in review.findings):
            warnings.append(f"{lens}: the verdict is CHANGES but it lists no blocker or major finding")
        if lens == MAINTAINABILITY:
            follow_ups.extend((lens, finding) for finding in review.findings)
        else:
            blocking.extend((lens, f) for f in review.findings if f.severity in BLOCKING_SEVERITIES)
            says_changes = says_changes or review.verdict == "CHANGES"

    if missing or invalid:
        verdict = "INCOMPLETE"
    elif blocking or says_changes:
        verdict = "CHANGES"
    else:
        verdict = "PASS"
    return PanelResult(verdict, blocking, follow_ups, missing, invalid, commit, warnings, carried, dict(not_run or {}))


# --------------------------------------------------------------------------- the summary file

def _cell(text: str) -> str:
    """Text safe inside a table cell: one line, with a literal ``|`` escaped."""
    return " ".join(text.split()).replace("|", "\\|")


def _line(text: str) -> str:
    return " ".join(text.split())


def _finding_table(pairs: list[tuple[str, Finding]]) -> list[str]:
    if not pairs:
        return ["None."]
    lines = ["| Lens | ID | Severity | Location | Finding | Fix |", "|---|---|---|---|---|---|"]
    for lens, f in pairs:
        lines.append("| " + " | ".join(_cell(part) for part in (lens, f.id, f.severity, f.location, f.summary, f.fix)) + " |")
    return lines


def render_panel_summary(result: PanelResult) -> str:
    """The summary text: ``VERDICT: ...``, ``Commit: <sha>``, then blocking, follow-ups, missing, invalid and warnings."""
    lines = [f"VERDICT: {result.verdict}", f"Commit: {result.commit}", ""]
    lines += ["## Blocking", *_finding_table(result.blocking), ""]
    lines += ["## Follow-ups", *_finding_table(result.follow_ups), ""]
    if result.carried:  # only in a later round that ran fewer lenses (F22)
        lines += ["## Carried", *[f"- {lens}: passed in round {rnd}, not run again" for lens, rnd in result.carried.items()], ""]
    if result.not_run:  # lenses whose when rule keeps them off this task (F26)
        lines += ["## Not run on this task", *[f"- {lens}: {_line(why)}" for lens, why in result.not_run.items()], ""]
    lines += ["## Missing", *[f"- {lens}" for lens in result.missing], *([] if result.missing else ["None."]), ""]
    lines += ["## Invalid", *[f"- {lens}: {_line(why)}" for lens, why in result.invalid.items()],
              *([] if result.invalid else ["None."]), ""]
    lines += ["## Warnings", *[f"- {_line(warning)}" for warning in result.warnings],
              *([] if result.warnings else ["None."])]
    return "\n".join(lines) + "\n"


def write_panel_summary(work_dir: Path, task: str, rnd: int, result: PanelResult) -> Path:
    """Write ``reviews/<task>-r<rnd>-panel.md`` (LF line endings, replaced in one step) and return its path."""
    if result.verdict not in PANEL_VERDICTS:
        raise ValueError(f"verdict {result.verdict!r} is not one of {', '.join(PANEL_VERDICTS)}")
    if not result.commit.strip() or re.search(r"[\r\n]", result.commit):
        raise ValueError(f"commit {result.commit!r} must be one non-empty line")
    path = panel_path(work_dir, task, rnd)
    path.parent.mkdir(parents=True, exist_ok=True)
    # Written beside the target and renamed over it, so a reader never sees half a summary: a cut-off
    # "VERDICT: PASS" with a cut-off commit would otherwise look like a pass.
    partial = path.with_name(path.name + ".partial")
    try:
        partial.write_text(render_panel_summary(result), encoding="utf-8", newline="\n")
        os.replace(partial, path)
    except BaseException:
        partial.unlink(missing_ok=True)
        raise
    return path


_PANEL_FILE = re.compile(r"(?P<task>.+)-r(?P<round>\d+)-panel\.md")
_NUMBER = re.compile(r"(\d+)")


def _task_order(task: str) -> tuple[tuple[int, int, str], ...]:
    """Sort key putting ``T2`` before ``T10`` and ``M1-T3`` before ``M1-T3a`` before ``M2-T1``."""
    return tuple((0, int(part), "") if part.isdigit() else (1, 0, part) for part in _NUMBER.split(task) if part)


def _passing_commit(path: Path) -> str | None:
    """The commit a panel summary records, or None unless it is a well-formed PASS."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = re.sub(r"\r\n?", "\n", text.removeprefix("﻿")).split("\n")
    if len(lines) < 2 or lines[0].rstrip() != "VERDICT: PASS" or not lines[1].startswith("Commit:"):
        return None
    return lines[1].removeprefix("Commit:").strip() or None


def latest_passing_commit(work_dir: Path) -> str | None:
    """The commit recorded by the newest passing panel summary under ``work_dir/reviews``, or None.

    Newest means the highest task (numbers compared as numbers) and, within it, the highest round; the
    modification time is not used because a checkout resets it.
    """
    best: tuple[tuple[tuple[int, int, str], ...], int] | None = None
    commit: str | None = None
    for path in (Path(work_dir) / "reviews").glob("*-panel.md"):
        match = _PANEL_FILE.fullmatch(path.name)
        passed = _passing_commit(path) if match else None
        if passed is None:
            continue
        key = (_task_order(match.group("task")), int(match.group("round")))
        if best is None or key > best:
            best, commit = key, passed
    return commit


def _summary_commit(path: Path) -> tuple[str, str] | None:
    """The verdict and commit a panel summary records, or None unless it is well formed."""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return None
    lines = re.sub(r"\r\n?", "\n", text.removeprefix("﻿")).split("\n")
    if len(lines) < 2 or not lines[0].startswith("VERDICT: ") or not lines[1].startswith("Commit:"):
        return None
    verdict, commit = lines[0].removeprefix("VERDICT: ").strip(), lines[1].removeprefix("Commit:").strip()
    return (verdict, commit) if verdict in PANEL_VERDICTS and commit else None


def latest_reviewed_commit(work_dir: Path, max_rounds: int) -> str | None:
    """The commit of the newest panel summary under ``work_dir/reviews`` that closed its task's review, or None.

    A summary closes the review when it is a PASS, or (F24) a CHANGES in round ``max_rounds`` or later whose
    disposition, ``reviews/disposition-<task>-r<N>.md``, exists: the task carried on with its unresolved findings
    recorded for later. Newest is as for ``latest_passing_commit``.
    """
    best: tuple[tuple[tuple[int, int, str], ...], int] | None = None
    commit: str | None = None
    reviews = Path(work_dir) / "reviews"
    for path in reviews.glob("*-panel.md"):
        match = _PANEL_FILE.fullmatch(path.name)
        found = _summary_commit(path) if match else None
        if found is None:
            continue
        verdict, sha = found
        task, rnd = match.group("task"), int(match.group("round"))
        closed = verdict == "PASS" or (
            verdict == "CHANGES" and rnd >= max_rounds and (reviews / f"disposition-{task}-r{rnd}.md").is_file()
        )
        if not closed:
            continue
        key = (_task_order(task), rnd)
        if best is None or key > best:
            best, commit = key, sha
    return commit


def format_target_commits(heads: dict[str, str]) -> str:
    """The ``Commit:`` value of a beside-layout summary: ``<path>@<sha>`` per target, in the order given."""
    return ", ".join(f"{path}@{sha}" for path, sha in heads.items())


def parse_target_commits(value: str) -> dict[str, str]:
    """The ``{path: sha}`` a ``format_target_commits`` value names. Raises ``ValueError`` for a value that does
    not name a commit per target (a bare sha is the in-repo form)."""
    commits: dict[str, str] = {}
    for part in value.split(","):
        path, at, sha = part.strip().rpartition("@")
        if not (at and path and sha):
            raise ValueError(f"expected one <path>@<sha> per target, comma separated, not {value!r}")
        commits[path] = sha
    return commits
