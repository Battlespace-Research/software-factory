"""Opt-in review attempts and category aggregation, shared by code and documents."""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
import uuid
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path

from swfactory.assignments import artifact_dir, latest, members, read_round
from swfactory.panel import MAINTAINABILITY, PanelResult, _finding_table, render_panel_summary
from swfactory.verdict import BLOCKING_SEVERITIES, DEFAULT_NIT_CAP, Finding, panel_path, read_review_file, review_path


def _label(role: str, reviewer: str) -> str:
    if not re.fullmatch(r"(?:lens-[a-z][a-z0-9_-]*|doc-reviewer-[ab])", role):
        raise ValueError(f"invalid review category {role!r}")
    if not re.fullmatch(r"[a-z][a-z0-9-]{0,31}", reviewer):
        raise ValueError(f"invalid reviewer {reviewer!r}")
    return role.removeprefix("lens-") + ("" if reviewer == "primary" else "--" + reviewer)


def report_path(work: Path, row: dict, role: str, reviewer: str) -> Path:
    path = review_path(work, row["artifact"], row["round"], _label(role, reviewer))
    if not path.resolve().is_relative_to(work.resolve()):
        raise ValueError("report outside work folder")
    return path


def _receipt(work, row, role, reviewer):
    directory = artifact_dir(work, row["artifact"]) / "reports"
    path = directory / f"r{row['round']}-{role}--{reviewer}.json"
    if not path.resolve().is_relative_to(work.resolve()):
        raise ValueError("receipt outside work folder")
    return path


def _replace(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        temp.write_bytes(data)
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def _binding(row, role, reviewer, token, pending=None):
    record = dict(assignment=row["digest"], role=role, reviewer=reviewer, attempt=token)
    if pending:
        record["pending"] = [asdict(f) for f in pending.values()]
    return record


def _checked_receipt(path, row, role, reviewer):
    record = json.loads(path.read_bytes())
    if not isinstance(record, dict) or not record.get("attempt"):
        raise ValueError("invalid review receipt")
    # Open attempts carry prior objections. Completed attempts also include any
    # newly raised blockers, even if the report later disappears.
    key = "outstanding" if "output" in record and "outstanding" in record else "pending"
    try:
        pending = {value["id"]: Finding(**value) for value in record.get(key, [])}
    except (KeyError, TypeError):
        raise ValueError("invalid pending findings") from None
    expected = _binding(row, role, reviewer, record["attempt"])
    if key in record:
        expected[key] = [asdict(f) for f in pending.values()]
    if "output" in record:
        expected["output"] = record["output"]
    if record != expected:
        raise ValueError("stale review receipt")
    return record, pending


@contextmanager
def _slot(work, row, role, reviewer):
    path = report_path(work, row, role, reviewer)
    receipt = _receipt(work, row, role, reviewer)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    from swfactory.sessions import record_lock
    with record_lock(work, receipt):
        run, _ = due(work, row)
        if reviewer not in [m["id"] for m in run.get(role, [])]:
            raise ValueError(f"{role}/{reviewer} is not due")
        yield path, receipt


def open_token(work, row, role, reviewer):
    """Return the pending receipt token, if any. Reject inconsistent receipts."""
    receipt = _receipt(work, row, role, reviewer)
    if not receipt.exists():
        return None
    record, _ = _checked_receipt(receipt, row, role, reviewer)
    return None if "output" in record else record["attempt"]


def begin_attempt(work: Path, row: dict, role: str, reviewer: str, *, reserve=None) -> str:
    """Invalidate credit before dispatch. Only finish_attempt may publish the staged bytes."""
    with _slot(work, row, role, reviewer) as (path, receipt):
        token = uuid.uuid4().hex
        pending = {}
        if receipt.exists() and role != "lens-" + MAINTAINABILITY:
            old, pending = _checked_receipt(receipt, row, role, reviewer)
            if "output" in old and "outstanding" not in old:
                # Upgrade older receipts before reserving new evidence.
                _update_outstanding(work, row, role, reviewer, old, pending)
        if reserve:
            reserve(token)
        prior = [p for p in (receipt, path) if p.exists()]
        if prior:
            # Keep archived filenames usable on Windows. The receipt carries the prior attempt ID.
            root = receipt.parent / "archive"
            root.mkdir(exist_ok=True)
            archive = Path(tempfile.mkdtemp(dir=root, prefix=""))
            for source in prior:
                source.rename(archive / source.name)
        _replace(receipt, json.dumps(_binding(row, role, reviewer, token, pending)).encode())
        return token


def replace_pending(receipt: Path, previous: dict, token: str, *, validate):
    """Archive by copy, then atomically replace the old receipt, retaining all pending findings."""
    archive = receipt.parent / "archive" / token / receipt.name
    if archive.exists():
        if json.loads(archive.read_bytes()) != previous:
            raise ValueError("different receipt already archived")
    else:
        _replace(archive, json.dumps(previous).encode())
    validate()
    _replace(receipt, json.dumps(dict(previous, attempt=token)).encode())


def finish_attempt(work: Path, row: dict, role: str, reviewer: str, token: str, output: bytes) -> Path:
    """The caller checks authority, target, current policy and evidence before publishing."""
    with _slot(work, row, role, reviewer) as (path, receipt):
        binding, pending = _checked_receipt(receipt, row, role, reviewer)
        if binding["attempt"] != token or "output" in binding:
            raise ValueError(f"superseded or duplicate attempt for {role}/{reviewer}")
        _replace(path, output)
        binding["output"] = hashlib.sha256(output).hexdigest()
        if role != "lens-" + MAINTAINABILITY:
            _update_outstanding(work, row, role, reviewer, binding, pending)
            binding.pop("pending", None)
            binding["outstanding"] = [asdict(f) for f in pending.values()]
        _replace(receipt, json.dumps(binding).encode())
        return path


@dataclass
class _History:
    # An open vote can have zero named findings (missing report or bare CHANGES).
    open: dict = field(default_factory=dict)
    passed: dict = field(default_factory=dict)
    carry: dict = field(default_factory=dict)
    policy: dict = field(default_factory=dict)

    def schedule(self, row, fresh=False):
        roster = row["roster"]
        for (role, name), (member, _) in self.open.items():
            current = next((m for m in roster.get(role, []) if m["id"] == name), None)
            if current is None or (member != current and not row.get("change")):
                raise ValueError(f"unresolved review by {role}/{name} cannot be dropped or reassigned")
        run, carried = {}, {}
        labels = set()
        for role, group in sorted(roster.items()):
            if group != members(row["policy"], role):
                raise ValueError(f"{role}: roster disagrees with frozen policy")
            run[role] = []
            for member in group:
                key = role, member["id"]
                label = _label(*key)
                if label in labels or label == "panel":
                    raise ValueError(f"duplicate or reserved review output {label}")
                labels.add(label)
                if member["rounds"] == "all" or self.passed.get(key) != member:
                    run[role].append(member)
            if role in self.carry and self.policy == row["policy"] and not row.get("change"):
                carried[role] = self.carry[role]
        if fresh or row.get("fresh") or row["artifact"] in ("spec", "plan") or len(carried) == len(run):
            carried.clear()
        return {k: v for k, v in run.items() if k not in carried}, carried


class _LostReport(ValueError):
    """A pre-snapshot receipt cannot reconstruct the missing review, even in a later round."""


def _credit(work, row, role, name, nit_cap, receipt):
    path = report_path(work, row, role, name)
    legacy = "output" in receipt and "outstanding" not in receipt and role != "lens-" + MAINTAINABILITY
    try:
        checksum = hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError as err:
        if legacy:
            raise _LostReport(f"restore {path.name} before replacing its vote") from err
        raise
    if checksum != receipt.get("output"):
        if legacy:
            raise _LostReport(f"restore {path.name} before replacing its vote")
        raise ValueError("stale report or incorrect assignment")
    if row["policy"].get("verification") in ("report", "required"):
        from swfactory.evidence import accepted
        if not accepted(work, row, role, name, receipt["attempt"], path):
            raise ValueError("missing or rejected attempt evidence")
    review = read_review_file(path, role.removeprefix("lens-"), nit_cap)
    if len({f.id for f in review.findings}) != len(review.findings):
        raise ValueError("duplicate finding ID in one report")
    if len({p.id for p in review.prior}) != len(review.prior):
        raise ValueError("duplicate earlier finding status")
    return review


def _update_outstanding(work, row, role, reviewer, binding, pending):
    try:
        review = _credit(work, row, role, reviewer, DEFAULT_NIT_CAP, binding)
    except _LostReport:
        raise
    except ValueError:
        return  # An invalid answer cannot resolve earlier findings. It remains retryable.
    _reconcile(pending, review)


def _reconcile(pending, review):
    """The same reviewer must explicitly address named blockers, including on retries."""
    for prior in review.prior:
        repeated = any(f.severity in BLOCKING_SEVERITIES and
                       f.summary.startswith(f"Repeats {prior.id}, not fixed:") for f in review.findings)
        if prior.status != "not fixed" or repeated:
            pending.pop(prior.id, None)
    pending.update((f.id, f) for f in review.findings if f.severity in BLOCKING_SEVERITIES)


def is_advisory(role: str) -> bool:
    """One authority rule for panel decisions and their read-only presentation."""
    return role == "lens-" + MAINTAINABILITY


def _collect(work, row, history, nit_cap, fresh=False):
    run, carried = history.schedule(row, fresh)
    history.carry = dict(carried)
    history.policy = row["policy"]
    result = PanelResult("PASS", [], [], [], {}, row["identity"], carried={
        role.removeprefix("lens-"): number for role, number in carried.items()
    })
    outcomes, other = [], []
    for role, group in run.items():
        advisory = is_advisory(role)
        for member in group:
            key = role, member["id"]
            label = _label(*key)
            history.passed.pop(key, None)
            _, pending = history.open.get(key, (member, {}))
            history.open[key] = member, pending
            try:
                receipt, prior = _checked_receipt(_receipt(work, row, *key), row, *key)
                pending.update(prior)
                review = _credit(work, row, *key, nit_cap, receipt)
            except _LostReport:
                raise
            except FileNotFoundError:
                result.missing.append(label)
                outcomes.append(f"- {label}: MISSING")
                continue
            except (OSError, ValueError) as err:
                result.invalid[label] = str(err)
                outcomes.append(f"- {label}: INVALID")
                continue
            outcomes.append(f"- {label}: {review.verdict} (attempt {receipt['attempt']}, SHA256 {receipt['output']})")
            result.warnings.extend(f"{label}: {warning}" for warning in review.warnings)
            if advisory:
                result.follow_ups.extend((label, f) for f in review.findings)
            else:
                _reconcile(pending, review)
                other.extend((label, f) for f in review.findings if f.severity not in BLOCKING_SEVERITIES)
            if not advisory and (review.verdict == "CHANGES" or pending):
                result.verdict = "CHANGES"
                result.blocking.extend((label, finding) for finding in pending.values())
            else:
                history.open.pop(key)
                history.passed[key] = member
        if not any(key[0] == role for key in history.open):
            history.carry[role] = row["round"]
    if result.missing or result.invalid:
        result.verdict = "INCOMPLETE"
    return result, outcomes, other


def _history(work, row, nit_cap=DEFAULT_NIT_CAP, *, candidate=False):
    current = latest(work, row["artifact"])
    if candidate:
        if row["round"] != (current["round"] + 1 if current else 1):
            raise ValueError("expected the next review round")
    elif current != row:
        raise ValueError("missing or superseded assignment")
    history = _History()
    for n in range(1, row["round"]):
        _collect(work, read_round(work, row["artifact"], n), history, nit_cap)
    return history


def validate_next(work: Path, row: dict) -> tuple[dict, dict]:
    """Check prior obligations before persisting a proposed assignment."""
    return _history(work, row, candidate=True).schedule(row)


def due(work: Path, row: dict, *, fresh=False) -> tuple[dict, dict]:
    """Return roles with all reviewers due, and carried role -> source round."""
    return _history(work, row).schedule(row, fresh)


def aggregate(work: Path, row: dict, roles: list[str], *, nit_cap=DEFAULT_NIT_CAP,
              not_run=None, fresh=False) -> tuple[PanelResult, str]:
    """roles are derived from the track and rules, independently of the available files."""
    try:
        if not roles or set(roles) != set(row["roster"]):
            raise ValueError("review categories differ from the required roster")
        history = _history(work, row, nit_cap)
        result, votes, other = _collect(work, row, history, nit_cap, fresh)
    except (ValueError, OSError) as err:
        result = PanelResult("INCOMPLETE", [], [], [], {"assignment": str(err)}, row["identity"])
        votes, other = [], []
    result.not_run = dict(not_run or {})
    text = render_panel_summary(result)
    if row["artifact"] in ("spec", "plan"):
        text = text.replace("Commit: ", f"Revision: {row['revision']}\nDocument SHA256: ", 1)
    lines = [text, f"Assignment SHA256: {row['digest']}", "", "## Votes", *votes]
    if other:
        lines.extend(["", "## Other findings", *_finding_table(other)])
    return result, "\n".join(lines) + "\n"


def save(work: Path, row: dict, summary: str) -> Path:
    if latest(work, row["artifact"]) != row:
        raise ValueError("superseded assignment")
    path = panel_path(work, row["artifact"], row["round"])
    _replace(path, summary.encode())
    return path
