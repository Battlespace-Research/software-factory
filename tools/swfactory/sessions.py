"""Cooperative, per-item ownership in the records repository's common Git directory."""
from __future__ import annotations

import errno
import json
import os
import re
import tempfile
import time
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

from swfactory.gitutil import run_git
from swfactory.tracks import track_for_id

LOCK_TIMEOUT = 5.0
HOSTS = ("codex", "claude")


class Refused(RuntimeError):
    """A valid request was refused. No transfer of ownership occurred."""


@contextmanager
def _lock(path: Path):
    # Never unlink this file. All contenders must lock the same inode, even after a crash.
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(".lock").open("a+b") as handle:
        handle.seek(0)
        deadline = time.monotonic() + LOCK_TIMEOUT
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError as err:
                if err.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                    raise
                if time.monotonic() >= deadline:
                    raise Refused(f"session lock busy for {path.stem}") from err
                time.sleep(.025)
        try:
            yield
        finally:
            if os.name == "nt":
                handle.seek(0)
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def _replace(path, state):
    with tempfile.NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as tmp:
        name = Path(tmp.name)
    try:
        with name.open("w", encoding="utf-8") as stream:
            json.dump(state, stream, sort_keys=True, allow_nan=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(name, path)
    finally:
        name.unlink(missing_ok=True)


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _lead(row):
    return (isinstance(row, dict) and row.get("host") in HOSTS
            and _text(row.get("session")) and _text(row.get("run")))


def _valid(state, item):
    if not (isinstance(state, dict) and set(state) == {"version", "item", "owner", "workers", "jobs", "history"}
            and type(state["version"]) is int and state["version"] == 1 and state["item"] == item
            and isinstance(state["workers"], dict) and isinstance(state["jobs"], dict)
            and isinstance(state["history"], list)):
        return False
    for entry in state["history"]:
        if not (isinstance(entry, dict) and entry.get("action") in ("release", "recover")
                and _lead(entry.get("owner")) and _text(entry.get("note")) and _text(entry.get("at"))
                and isinstance(entry.get("snapshot"), dict)):
            return False
    return (state["owner"] is None or _lead(state["owner"])) and not state["workers"] and not state["jobs"]


class Session:
    """Local state shared by worktrees. For transfers the CLI supplies a snapshot callable.

    It runs under the item lock and returns a JSON object with the item status, target
    revisions, approvals and pending work. A previous snapshot cannot be skipped on acquire.
    """

    def __init__(self, records: Path, item: str):
        track_for_id(item)
        if not re.fullmatch(r"[A-Z]+-[0-9]+[a-z]?", item):
            raise ValueError("use a canonical item ID")
        common = run_git(records, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.path = Path(common) / "sw-factory" / "sessions" / f"{item}.json"
        self.item = item

    def _read(self):
        try:
            state = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return dict(version=1, item=self.item, owner=None, workers={}, jobs={}, history=[])
        except (ValueError, RecursionError) as err:
            raise ValueError(f"cannot read {self.path}: {err}") from err
        if not _valid(state, self.item):
            raise ValueError(f"invalid session state in {self.path}")
        return state

    @contextmanager
    def _edit(self):
        with _lock(self.path):
            state = self._read()
            yield state
            if not _valid(state, self.item):
                raise ValueError("invalid session change")
            _replace(self.path, state)

    def _reply(self, state, action, **values):
        return dict(action=action, item=self.item, owner=state["owner"], workers=state["workers"],
                    jobs=state["jobs"], transfer=next(reversed(state["history"]), None), **values)

    def status(self):
        # No files are created by a first observer. Concurrent acquisition linearizes after that read.
        if not self.path.with_suffix(".lock").exists() and not self.path.exists():
            return self._reply(dict(owner=None, workers={}, jobs={}, history=[]), "status")
        with _lock(self.path):
            return self._reply(self._read(), "status")

    def acquire(self, host, session, snapshot=None, *, accept=None, note=None):
        if host not in HOSTS or not _text(session):
            raise ValueError("expected --host codex or claude and a nonempty --session")
        with self._edit() as state:
            if state["owner"]:
                raise Refused(f"{self.item} already has a lead")
            if (accept is not None or note is not None) and not (_text(accept) and _text(note)):
                raise ValueError("--accept-handoff requires the previous run ID and a nonempty --note")
            last = state["history"][-1] if state["history"] else None
            if accept and (not last or last["owner"]["run"] != accept):
                raise Refused("handoff does not match the previous run")
            if last and last["snapshot"]:
                if not snapshot:
                    raise Refused("inspect the previous handoff before taking ownership")
                expected, current = last["snapshot"], snapshot()
                # Branch and HEAD are context for the operator. A linked checkout may use a
                # different branch, and unrelated item commits move the shared records HEAD.
                keys = (expected.keys() | current.keys()) - {"branch", "records"}
                changed = sorted(k for k in keys if expected.get(k) != current.get(k))
                if changed:
                    if not accept:
                        raise Refused("handoff changed, check " + ", ".join(changed) + " before continuing")
                    last["accepted"] = dict(host=host, session=session, changed=changed, note=note,
                                            at=datetime.now(timezone.utc).isoformat(), snapshot=current)
            run = uuid.uuid4().hex
            state["owner"] = dict(host=host, session=session, run=run)
            return self._reply(state, "acquire", run=run)

    def _identity(self, state):
        session = os.getenv("SW_FACTORY_SESSION")
        run = os.getenv("SW_FACTORY_RUN")
        owner = state["owner"]
        if owner and session == owner["session"] and run == owner["run"]:
            return "lead", owner
        raise Refused(f"{self.item}: missing or stale SW_FACTORY_SESSION or SW_FACTORY_RUN")

    def _require_lead(self, state):
        identity, owner = self._identity(state)
        if identity != "lead":
            raise Refused("this action requires the current lead")
        return owner

    def check(self):
        with _lock(self.path):
            state = self._read()
            identity, row = self._identity(state)
            return self._reply(state, "check", identity=identity, assignment=row.get("assignment"))

    def _transfer(self, state, action, note, snapshot):
        if not _text(note):
            raise ValueError("a nonempty --note is required")
        state["history"].append(dict(action=action, at=datetime.now(timezone.utc).isoformat(),
                                     owner=state["owner"], note=note,
                                     snapshot=snapshot() if snapshot else {}))
        state.update(owner=None, workers={}, jobs={})
        return self._reply(state, action)

    def release(self, note, snapshot=None):
        with self._edit() as state:
            self._require_lead(state)
            if state["workers"] or state["jobs"]:
                raise Refused("drain active workers and jobs before release")
            return self._transfer(state, "release", note, snapshot)

    def recover(self, expected_run, owner_confirmed, drained, note, snapshot=None):
        with self._edit() as state:
            if owner_confirmed is not True or drained is not True:
                raise ValueError("confirm the owner's decision and that all work has stopped")
            if not state["owner"] or state["owner"]["run"] != expected_run:
                raise Refused("the expected run is no longer current")
            return self._transfer(state, "recover", note, snapshot)
