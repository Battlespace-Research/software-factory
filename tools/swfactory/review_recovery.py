"""Resume one stopped reviewer command as a host attempt, under its reviewer lock."""
from __future__ import annotations

import json
import uuid
from pathlib import Path

from swfactory import evidence, roster
from swfactory.assignments import digest
from swfactory.sessions import Refused


def marker_path(pending: Path) -> Path:
    return pending.with_suffix(".recovery.json")


def _read_marker(path):
    marker = json.loads(path.read_bytes())
    if not isinstance(marker, dict) or marker.pop("digest", None) != digest(marker):
        raise Refused("invalid replacement record")
    return marker


def unfinished(pending, current):
    """The receipt is authoritative if the process exited just before marker removal."""
    path = marker_path(pending)
    if not path.exists():
        return False
    marker = _read_marker(path)
    if current and marker["request"]["old"] == current:
        return True
    path.unlink()
    return False


def replace(work, binding, pending, token, identity, metadata, lead, *, validate, claim):
    """The marker gives the new token a durable identity before the old evidence closes.

    For an interrupted write, the records on disk determine the next step. The
    original receipt remains live until replacement of that file commits the handoff.
    """
    row, role, reviewer = binding["frozen"], binding["role"], binding["reviewer"]["id"]
    output = Path(binding["output"])
    path = marker_path(pending)
    request = dict(identity, role=role, reviewer=reviewer, output=str(output), old=token,
                   metadata=digest(metadata), item=work.name)
    with roster._slot(work, row, role, reviewer) as (_, receipt):
        previous, _ = roster._checked_receipt(receipt, row, role, reviewer)
        if not token or previous["attempt"] != token or "output" in previous:
            raise Refused("expected the pending command token")
        if path.exists():
            marker = _read_marker(path)
            if marker.get("request") != request:
                raise Refused("resume with the original lead, assignment, token and reviewer session")
        else:
            if pending.exists():
                raise Refused("cannot replace a native attempt")
            number, current = evidence.latest_attempt(work, row, role, reviewer)
            if not current or current.get("status") != "open":
                raise Refused("expected an open command")
            marker = dict(request=request, receipt=previous, new=uuid.uuid4().hex,
                          number=number, fallback=current.get("fallback"))
        if marker["receipt"] != previous:
            raise Refused("review receipt changed during replacement")
        old = evidence.context(row, role, reviewer, token, output, session=identity["leader"],
                               fallback=marker["fallback"])
        new = evidence.context(row, role, reviewer, marker["new"], output, session=identity["session"])
        native = dict(identity, token=new["token"])

        def state(*, ready=False):
            validate()
            if roster._checked_receipt(receipt, row, role, reviewer)[0] != previous:
                raise Refused("review receipt changed during replacement")
            latest = evidence.replacement_state(work, old, new, marker["number"], lead, metadata)
            if ready and (not pending.exists() or latest["token"] != new["token"]):
                raise Refused("replacement reservation is no longer pending")
            if pending.exists() and (latest["token"] != new["token"] or json.loads(pending.read_bytes()) != native):
                raise Refused("different host attempt pending")
            return latest

        record = state()
        if not path.exists():
            # The original evidence must still be open on the first request.
            if record["token"] != token or record["status"] != "open":
                raise Refused("expected the latest open command")
            claim()
            state()
            roster._replace(path, json.dumps(dict(marker, digest=digest(marker))).encode())
        else:
            claim()
        record = state()
        if record["token"] == token and record["status"] == "open":
            evidence.finish(work, old, success=False, lead=lead)
            record = state()
        if record["token"] == token:
            evidence.start(work, new, metadata, lead=lead)
            record = state()
        if not pending.exists():
            roster._replace(pending, json.dumps(native).encode())
        state(ready=True)
        roster.replace_pending(receipt, previous, new["token"], validate=lambda: state(ready=True))
        path.unlink()
        return record
