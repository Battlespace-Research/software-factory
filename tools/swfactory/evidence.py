"""Per-attempt execution evidence. The caller guards dispatch and publication.

Only the command adapter observes provider output. Relayed host metadata is a
claim, even when it contains every field. No current source can prove effort.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path

from swfactory.assessment_identity import evidence_member, is_assessment
from swfactory.assignments import active_assignment, artifact_dir, digest, members
from swfactory.roles import profile_table
from swfactory.sessions import record_lock


@dataclass(frozen=True)
class Observation:
    source: str
    session: str | None = None
    model: str | None = None
    effort: str | None = None
    conflict: bool = False
    observed_at: str | None = None


def _text(value):
    return value if isinstance(value, str) and value.strip() else None


def command_observation(provider: str, stdout: str) -> Observation:
    """Extract only correlation IDs and attested fields from one successful process."""
    if provider == "claude":
        try:
            data = json.loads(stdout)
        except ValueError:
            return Observation("unknown")
        if (not isinstance(data, dict) or data.get("type") != "result"
                or data.get("subtype") != "success" or data.get("is_error") is not False):
            return Observation("unknown")
        session = _text(data.get("session_id"))
        usage = data.get("modelUsage")
        model = _text(next(iter(usage))) if session and isinstance(usage, dict) and len(usage) == 1 else None
        return Observation("claude-result", session, model)
    if provider == "openai":
        threads = set()
        for line in stdout.splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict) and event.get("type") == "thread.started":
                if thread := _text(event.get("thread_id")):
                    threads.add(thread)
        return Observation("codex-exec", next(iter(threads)) if len(threads) == 1 else None,
                           conflict=len(threads) > 1)
    return Observation("unknown")


def host_observation(session: str, metadata: dict | None) -> Observation:
    """Relayed thread data can flag discrepancies but cannot verify a field."""
    if metadata is None:
        return Observation("unknown")
    if not isinstance(metadata, dict) or not session or metadata.get("thread_id") != session:
        raise ValueError("host metadata must identify the matching session")
    when = _text(metadata.get("observed_at"))
    if not when or datetime.fromisoformat(when).tzinfo is None:
        raise ValueError("host observation requires observed_at with timezone")
    return Observation("host-reported", session, _text(metadata.get("model")),
                       _text(metadata.get("reasoningEffort")), observed_at=when)


def evaluate(mode: str, requested: dict, *samples: Observation) -> dict:
    """Compare exact identifiers. A conflict takes precedence over missing data."""
    if mode not in ("off", "report", "required"):
        raise ValueError("invalid verification policy")
    if mode == "off":
        return dict(status="off", allowed=True)
    observations = [sample for sample in samples if sample.source != "host-reported"]
    reports = [sample for sample in samples if sample.source == "host-reported"]
    seen = {}
    discrepancies = []
    conflict = any(sample.conflict for sample in observations)
    for key in ("model", "effort"):
        values = {getattr(sample, key) for sample in observations} - {None}
        seen[key] = next(iter(values)) if len(values) == 1 else None
        conflict |= bool(values - {requested[key]})
        if any(getattr(report, key) not in (None, requested[key]) for report in reports):
            discrepancies.append(key)
    status = "mismatch" if conflict else "match" if all(seen.values()) else "unknown"
    return dict(status=status, observed=seen, discrepancies=discrepancies,
                allowed=status == "match" or (mode == "report" and status == "unknown"))


def preview(mode: str, provider: str, *, command: bool) -> dict:
    """Describe a capability without claiming a run happened."""
    source, gaps = [], ["model", "effort"]
    if command and provider == "claude":
        source, gaps = ["Claude result modelUsage (single model only)"], ["effort"]
    elif provider == "openai":
        source = ["Codex exec thread_id (correlation only)" if command else "host-reported (unverified)"]
    return dict(sources=source, gaps=gaps, evidence_ready=mode != "required" or not gaps,
                verification=mode, proof=False)


def check_lead(cfg, host, session, metadata=None) -> dict:
    """Call before acquisition, guarded mutations and completion, including without ownership."""
    mode = (cfg.orchestration or {}).get("verification", "off")
    if mode == "off":
        return evaluate(mode, {})
    vendor = "openai" if host == "codex" else host
    binding = asdict(profile_table(cfg, vendor).roles["author"].bindings[vendor])
    sample = host_observation(session, metadata)
    result = evaluate(mode, binding, sample)
    if not result["allowed"]:
        raise ValueError("lead cannot verify the requested model and effort")
    return dict(result, requested=binding, observation=asdict(sample))


def context(row: dict, role: str, reviewer: str, token: str, output: Path, *,
            session: str, run=None, grant=None, fallback=False) -> dict:
    """Rebuild from live authority and the frozen assignment when publishing.

    The token comes from begin_attempt for a review or a unique invocation ID
    for other work. Only a digest of the worker grant is kept.
    """
    if not _text(session) or not _text(token) or type(fallback) is not bool:
        raise ValueError("missing session or attempt token, or invalid fallback")
    member = next((entry for entry in row["roster"].get(role, []) if entry["id"] == reviewer), None)
    if not member and is_assessment(reviewer):
        member = evidence_member(row, role, reviewer, output)
    tester = role == "tester" and re.fullmatch(r"tester-[1-9][0-9]*", reviewer)
    if tester:
        if output.name != f"{row['artifact']}-{reviewer}.md" or output.parent.name != "reviews":
            raise ValueError("tester report differs from the assignment")
        member = members(row["policy"], role)[0]
    if not member or (fallback and reviewer != "primary" and not tester):
        raise ValueError("unknown assignment or no configured fallback")
    primary = {key: member[key] for key in ("model", "effort")}
    requested = row["policy"]["roles"][role]["fallback"] if fallback else primary
    return dict(item=row["item"], assignment=row["digest"], artifact=row["artifact"],
                identity=row["identity"], revision=row.get("revision"), round=row["round"],
                role=role, reviewer=reviewer, token=token, output=str(output.resolve()),
                session=session, run=run, grant=digest(grant) if grant else None,
                provider=member["provider"], primary=primary, fallback=fallback,
                model=requested["model"], effort=requested["effort"],
                verification=row["policy"]["verification"])


def _folder(work, ctx):
    role, reviewer, number = ctx["role"], ctx["reviewer"], ctx["round"]
    if (not re.fullmatch("[a-z][a-z0-9_-]*", role) or not re.fullmatch("[a-z][a-z0-9-]{0,31}", reviewer)
            or type(number) is not int or number < 0
            or (number == 0 and not is_assessment(reviewer))):
        raise ValueError("invalid evidence assignment")
    path = artifact_dir(work, ctx["artifact"]) / f"r{number}" / f"{role}--{reviewer}"
    if not path.resolve().is_relative_to(work.resolve()):
        raise ValueError("evidence outside work folder")
    return path


def _binding(work, ctx):
    row = active_assignment(work, ctx["artifact"])
    if not row:
        raise ValueError("missing assignment")
    path = Path(ctx["output"]).resolve()
    expected = context(row, ctx["role"], ctx["reviewer"], ctx["token"], path,
                       session=ctx["session"], run=ctx["run"], fallback=ctx["fallback"])
    if dict(expected, grant=ctx["grant"]) != ctx:
        raise ValueError("assignment is no longer current")
    return dict(ctx, output=path.relative_to(work.resolve()).as_posix())


def _last(folder: Path):
    paths = list(folder.glob("attempt-*.json"))
    if not paths:
        return 0, None
    number = max(int(p.stem.removeprefix("attempt-")) for p in paths)
    if number != len(paths):
        raise ValueError("invalid attempt history")
    return number, _read_attempt(folder, number)


def _read_attempt(folder, number):
    path = folder / f"attempt-{number}.json"
    if not path.resolve().is_relative_to(folder.resolve()):
        raise ValueError("invalid attempt history")
    record = json.loads(path.read_bytes())
    if (not isinstance(record, dict) or record.get("version") != 1 or record.get("attempt") != number
            or record.get("digest") != digest({k: v for k, v in record.items() if k != "digest"})):
        raise ValueError("invalid evidence record")
    return record


def _save(folder, record, *, create):
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"attempt-{record['attempt']}.json"
    temp = folder / f".{uuid.uuid4().hex}.tmp"
    record.pop("digest", None)
    record["digest"] = digest(record)
    try:
        temp.write_text(json.dumps(record, indent=2, sort_keys=True), encoding="utf-8")
        if create:
            os.link(temp, path)
        else:
            temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
    return record


def latest_attempt(work, row, role, reviewer):
    return _last(_folder(work, dict(artifact=row["artifact"], round=row["round"], role=role, reviewer=reviewer)))


def replacement_state(work, old, new, number, lead, metadata):
    """Allow exactly the old command or its one pending successor. Caller holds the reviewer lock."""
    folder = _folder(work, old)
    index, latest = _last(folder)
    if index not in (number, number + 1) or latest is None:
        raise ValueError("a newer attempt superseded this replacement")
    command = latest if index == number else _read_attempt(folder, number)

    def matches(record, ctx, sample):
        expected = _binding(work, ctx)
        expected.update(requested=dict(model=ctx["model"], effort=ctx["effort"]),
                        start_observation=asdict(host_observation(ctx["session"], sample)), allowed=False)
        origin = record.get("lead_start", {})
        if not isinstance(origin, dict) or any(origin.get(k) != lead.get(k)
                                              for k in ("session_sha256", "host") if k in origin):
            return False
        return all(k in record and record[k] == v for k, v in expected.items())

    if (not matches(command, old, None) or command.get("status") not in ("open", "failed")
            or command.get("source") != "unknown"):
        raise ValueError("the open command does not match the original lead and assignment")
    if index != number and (command["status"] != "failed" or latest.get("status") != "open"
                            or not matches(latest, new, metadata)):
        raise ValueError("expected only the matching replacement reservation")
    return latest


def is_open(work, row, role, reviewer, run):
    """Only a current open attempt in the same ownership run blocks a retry."""
    _, previous = latest_attempt(work, row, role, reviewer)
    return bool(previous and previous["status"] == "open" and previous["run"] == run)


def start(work: Path, ctx: dict, metadata=None, *, lead=None) -> dict:
    """Reserve the next sequential attempt under the caller's item guard."""
    if ctx["verification"] == "required":
        raise ValueError("current providers cannot verify effort before dispatch")
    if ctx["verification"] != "report":
        raise ValueError("evidence recording is disabled")
    binding = _binding(work, ctx)
    folder = _folder(work, ctx)
    with record_lock(work, folder / "attempts"):
        return _reserve(folder, binding, ctx, metadata, lead)


def _reserve(folder, binding, ctx, metadata, lead):
    number, previous = _last(folder)
    if previous and previous["token"] == ctx["token"]:
        raise ValueError("duplicate attempt")
    claim = host_observation(ctx["session"], metadata)
    requested = dict(model=ctx["model"], effort=ctx["effort"])
    record = dict(binding, version=1, attempt=number + 1, requested=requested, status="open", allowed=False,
                  started_at=datetime.now(timezone.utc).isoformat(), start_observation=asdict(claim),
                  source=claim.source, observed=dict(model=None, effort=None))
    if lead:
        record["lead_start"] = lead
    return _save(folder, record, create=True)


def _validate_source(ctx, sample):
    if sample.source == "host-reported":
        if sample.session != ctx["session"] or not sample.observed_at:
            raise ValueError("host evidence for a different session")
        return
    if sample.source == "unknown" and not sample.model and not sample.effort:
        return
    if sample.source == "codex-exec" and ctx["provider"] == "openai" and not sample.model and not sample.effort:
        return
    if sample.source == "claude-result" and ctx["provider"] == "claude" and not sample.effort:
        if not sample.model or sample.session:
            return
    raise ValueError("unavailable observation source or field")


def finish(work: Path, ctx: dict, *, observation=None, metadata=None, output: bytes | None = None,
           success=True, lead=None) -> dict:
    """Close the matching attempt. Publish only these bytes and only if allowed."""
    binding = _binding(work, ctx)
    folder = _folder(work, ctx)
    if not folder.is_dir():
        raise ValueError("no open attempt")
    with record_lock(work, folder / "attempts"):
        _, record = _last(folder)
        if not record or record["status"] != "open" or any(record.get(k) != v for k, v in binding.items()):
            raise ValueError("late or duplicate evidence for changed assignment")
        if observation is not None and metadata is not None:
            raise ValueError("command and host evidence are mutually exclusive")
        sample = observation or host_observation(ctx["session"], metadata)
        _validate_source(ctx, sample)
        first = Observation(**record["start_observation"])
        record.update(evaluate(ctx["verification"], record["requested"], first, sample))
        if not success:
            record.update(allowed=False, status="failed")
        record.update(finished_at=datetime.now(timezone.utc).isoformat(),
                      source=sample.source, finish_observation=asdict(sample),
                      output_sha256=hashlib.sha256(output).hexdigest() if output is not None else None)
        if lead:
            record["lead_finish"] = lead
        return _save(folder, record, create=False)


def accepted(work: Path, row: dict, role: str, reviewer: str, token: str, path: Path, *,
             reviewer_session=None) -> bool:
    """Recheck even older rounds (including carried votes) against their own frozen policy."""
    if row["policy"]["verification"] == "off":
        return True
    try:
        ctx = context(row, role, reviewer, token, path, session="lookup")
        _, record = _last(_folder(work, ctx))
        if not record or record["status"] not in ("unknown", "match") or record["allowed"] is not True:
            return False
        expected = context(row, role, reviewer, token, path, session=record["session"],
                           run=record["run"], fallback=record["fallback"])
        expected.update(output=path.resolve().relative_to(work.resolve()).as_posix(), grant=record["grant"])
        samples = [Observation(**record[key]) for key in ("start_observation", "finish_observation")]
        if reviewer_session and (samples[-1].source not in ("codex-exec", "claude-result")
                                 or samples[-1].session != reviewer_session):
            return False
        for sample in samples:
            _validate_source(expected, sample)
        requested = dict(model=expected["model"], effort=expected["effort"])
        decision = evaluate(expected["verification"], requested, *samples)
        return (decision["allowed"] and record["requested"] == requested
                and all(record.get(k) == v for k, v in {**expected, **decision}.items())
                and record["output_sha256"] == hashlib.sha256(path.read_bytes()).hexdigest())
    except (OSError, TypeError, ValueError, KeyError):
        return False
