"""Recheck an opted-in task before applying the normal Git merge checks."""
from __future__ import annotations

from pathlib import Path

from swfactory.assignments import latest, same_revision
from swfactory.review_exception import ReviewCheck, check_panel
from swfactory.panel import _task_order
from swfactory.roster import aggregate
from swfactory.verdict import DEFAULT_NIT_CAP


def latest_code(work: Path) -> dict:
    """The highest assigned task and round, even when its summary is absent."""
    tasks = [p.name for p in (work / "assignments").iterdir()
             if p.is_dir() and p.name not in ("spec", "plan")]
    if not tasks:
        raise ValueError("missing code review assignment")
    row = latest(work, max(tasks, key=_task_order))
    if not row:
        raise ValueError("missing code review round")
    return row


def require_code(work: Path, cfg, row: dict, roles: list[str], reviewed_commit: str | None = None,
                 *, nit_cap=DEFAULT_NIT_CAP, not_run=None, decision=None) -> ReviewCheck:
    """Validate the selected assignment, its saved summary and any owner decision together."""
    if reviewed_commit is not None and not same_revision(reviewed_commit, row["identity"]):
        raise ValueError("--reviewed-commit differs from the current assignment")
    result, summary = aggregate(work, row, roles, nit_cap=nit_cap, not_run=not_run)
    return check_panel(work, cfg, row, result, summary, decision)
