"""Cooperative, per-item ownership in the records repository's common Git directory."""
from __future__ import annotations

import errno
import hashlib
import json
import os
import re
import tempfile
import time
import uuid
from collections.abc import Callable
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
    owner, workers, jobs = state["owner"], state["workers"], state["jobs"]
    if owner is None:
        return not workers and not jobs
    if not _lead(owner):
        return False
    assigned = set()
    for name, grant in workers.items():
        if not (isinstance(grant, dict) and grant.get("session") == name and name != owner["session"]
                and all(_text(grant.get(k)) for k in ("session", "run", "assignment", "output", "digest"))
                and grant["assignment"] not in assigned and grant.get("lead") == owner["run"]):
            return False
        assigned.add(grant["assignment"])
    for key, job in jobs.items():
        if not (isinstance(job, dict) and _text(key) and job.get("lead") == owner["run"]
                and all(_text(job.get(k)) for k in ("session", "run", "token", "output", "digest"))
                and job.get("kind") in ("command", "native")):
            return False
        actor = owner if job["session"] == owner["session"] else workers.get(job["session"])
        if not actor or actor["run"] != job["run"]:
            return False
        if actor != owner and (actor["assignment"] != key or job["kind"] != "command"
                               or actor["output"] != job["output"] or actor["digest"] != job["digest"]):
            return False
    return True


Resolver = Callable[[str], dict]


def _binding(resolve: Resolver, key, output=None):
    """Resolve under the item lock at registration, launch and publication.

    Return a fresh JSON-serializable mapping including the designated absolute
    output path as a string and every input whose change invalidates a result.
    All fields enter the digest. Never reuse a cached launch-time binding.
    """
    row = resolve(key)
    if not isinstance(row, dict) or not _text(row.get("output")):
        raise ValueError("assignment needs a designated output")
    if output is not None and str(output) != row["output"]:
        raise Refused("output differs from the assignment")
    return dict(output=row["output"], digest=job_digest(row))


def job_digest(row) -> str:
    """Digest the exact resolved inputs saved at job start."""
    data = json.dumps(row, sort_keys=True, allow_nan=False).encode()
    return hashlib.sha256(data).hexdigest()


def _matches(row, binding):
    return row["digest"] == binding["digest"] and row["output"] == binding["output"]


class Session:
    """Local state shared by worktrees. For transfers the CLI supplies a snapshot callable.

    It runs under the item lock and returns a JSON object with the item status, target
    revisions, approvals and pending work. A previous snapshot cannot be skipped on acquire.
    """

    def __init__(self, records: Path, item: str, *, check_lead=None, registry=None):
        track_for_id(item)
        if not re.fullmatch(r"[A-Z]+-[0-9]+[a-z]?", item):
            raise ValueError("use a canonical item ID")
        common = run_git(records, "rev-parse", "--path-format=absolute", "--git-common-dir")
        self.path = Path(common) / "sw-factory" / "sessions" / f"{item}.json"
        self.item = item
        self.registry = registry
        self.check_lead = check_lead
        self.last_lead = None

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

    def acquire(self, host, session, snapshot=None, *, accept=None, note=None, machine=None, resources=()):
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
                # A linked checkout may use another branch at the same product revision.
                if (expected.get("root_checkout") != current.get("root_checkout")
                        and expected.get("root_common") == current.get("root_common")):
                    changed = [k for k in changed if k not in ("root_checkout", "root_branch")]
                if changed:
                    if not accept:
                        raise Refused("handoff changed, check " + ", ".join(changed) + " before continuing")
                    last["accepted"] = dict(host=host, session=session, changed=changed, note=note,
                                            at=datetime.now(timezone.utc).isoformat(), snapshot=current)
            observed = self.check_lead(host, session) if self.check_lead else None
            run = uuid.uuid4().hex
            state["owner"] = dict(host=host, session=session, run=run)
            if observed and observed["status"] != "off":
                state["owner"]["evidence"] = observed
            if self.registry:
                state["owner"]["claim"] = self.registry.acquire(self.item, machine, resources, run)
            elif resources:
                raise Refused("resource reservations require coordination.remote")
            return self._reply(state, "acquire", run=run)

    def _identity(self, state):
        session = os.getenv("SW_FACTORY_SESSION")
        run = os.getenv("SW_FACTORY_RUN")
        owner = state["owner"]
        actor = owner if owner and session == owner["session"] else state["workers"].get(session)
        if not actor or run != actor["run"]:
            raise Refused(f"{self.item}: missing or stale SW_FACTORY_SESSION or SW_FACTORY_RUN")
        if self.registry:
            self.registry.check(self.item, owner["run"])
        elif "claim" in owner:
            raise Refused("restore coordination settings before using this session")
        if self.check_lead:
            self.last_lead = self.check_lead(owner["host"], owner["session"])
        return ("lead" if actor is owner else "worker"), actor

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
        owner = state["owner"]
        if self.registry and action == "release":
            self.registry.release(self.item, owner["run"])
        elif self.registry and "claim" in owner:
            # Confirmed local recovery after another machine recovered the remote
            # may clear this local record only. Never retire a replacement claim.
            claim = self.registry.status()["claims"].get(self.item)
            if claim and claim["id"] == owner["claim"]["id"]:
                self.registry.release(self.item, owner["run"])
        elif "claim" in owner:
            raise Refused("restore coordination settings before recovering this session")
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

    @contextmanager
    def mutation(self, *, native=None):
        """Check and execute one short mutation in a single critical section."""
        with _lock(self.path):
            state = self._read()
            owner = self._require_lead(state)
            if native:
                active = state["jobs"].get(native)
                if not active or active["kind"] != "native" or active["run"] != owner["run"]:
                    raise Refused("session begin is required for this native assignment")
                if native.split(":")[2:3] == ["tester"]:
                    owner = dict(owner, native_job_digest=active["digest"])
            # Keep the acquisition sample in session state. Native publication uses this operation's sample.
            if self.last_lead and self.last_lead["status"] != "off":
                owner = dict(owner, evidence=self.last_lead)
            yield owner

    def register(self, worker, assignment, resolve):
        if not _text(worker) or not _text(assignment):
            raise ValueError("expected --worker and --assignment")
        with self._edit() as state:
            owner = self._require_lead(state)
            workers = state["workers"]
            if (worker == owner["session"] or worker in workers or assignment in state["jobs"]
                    or any(g["assignment"] == assignment for g in workers.values())):
                raise Refused("worker or assignment already in use")
            run = uuid.uuid4().hex
            workers[worker] = dict(session=worker, lead=owner["run"], run=run, assignment=assignment,
                                   **_binding(resolve, assignment))
            return self._reply(state, "register", run=run, worker=worker, assignment=assignment)

    def unregister(self, worker):
        with self._edit() as state:
            self._require_lead(state)
            if worker not in state["workers"] or any(j["session"] == worker for j in state["jobs"].values()):
                raise Refused("worker is missing or busy")
            del state["workers"][worker]
            return self._reply(state, "unregister", worker=worker)

    def _start(self, state, key, resolve, kind, worker_ok=False, output=None):
        identity, actor = self._identity(state)
        if identity == "worker":
            if not worker_ok or key != actor["assignment"] or str(output) != actor["output"]:
                raise Refused("worker must run only the registered assignment and output")
        elif any(w["assignment"] == key for w in state["workers"].values()):
            raise Refused("assignment belongs to a worker")
        if key in state["jobs"]:
            raise Refused("job already active")
        binding = _binding(resolve, key, output)
        if identity == "worker" and not _matches(actor, binding):
            raise Refused("worker assignment changed")
        if any(j["output"] == binding["output"] for j in state["jobs"].values()):
            raise Refused("output already in use")
        job = dict(kind=kind, token=uuid.uuid4().hex, lead=state["owner"]["run"],
                   session=actor["session"], run=actor["run"], **binding)
        state["jobs"][key] = job
        return job

    def begin(self, assignment, resolve):
        with self._edit() as state:
            self._start(state, assignment, resolve, "native")
            return self._reply(state, "begin", assignment=assignment)

    def end(self, assignment):
        """Drain a native job without publishing or crediting any result."""
        with self._edit() as state:
            owner = self._require_lead(state)
            job = state["jobs"].get(assignment)
            if (not job or job["kind"] != "native" or job["session"] != owner["session"]
                    or job["run"] != owner["run"]):
                raise Refused("no matching native job")
            del state["jobs"][assignment]
            return self._reply(state, "end", assignment=assignment)

    @contextmanager
    def job(self, key, resolve, *, worker_ok=False, output=None):
        """Record the job before releasing the lock. Never hold it across a model call."""
        with self._edit() as state:
            job = self._start(state, key, resolve, "command", worker_ok, output)
        try:
            yield _Job(self, key, job, resolve)
        finally:
            with _lock(self.path):
                state = self._read()
                if state["jobs"].get(key) == job:
                    del state["jobs"][key]
                    _replace(self.path, state)


class _Job:
    def __init__(self, session, key, record, resolve):
        self.session, self.key, self.record, self.resolve = session, key, record, resolve

    @contextmanager
    def publish(self):
        """Hold the item lock across final validation and the actual replacement."""
        with _lock(self.session.path):
            state = self.session._read()
            _, actor = self.session._identity(state)
            if (state["jobs"].get(self.key) != self.record or actor["run"] != self.record["run"]
                    or not _matches(self.record, _binding(self.resolve, self.key))):
                raise Refused("stale job, identity or assignment changed")
            yield actor


def save_observation(records, item, action, sample):
    """Keep an immutable operation sample outside the checkout and the gate input snapshot."""
    if any((path / ".git").exists() for path in (records, *records.parents)):
        common = run_git(records, "rev-parse", "--path-format=absolute", "--git-common-dir")
        folder = Path(common) / "sw-factory" / "lead-evidence" / item.id
    else:
        # Projects not initialized in Git have neither a common directory nor a clean-tree gate.
        folder = item.path / "lead-evidence"
    folder.mkdir(parents=True, exist_ok=True)
    when = datetime.now(timezone.utc)
    name = f"{when:%Y%m%dT%H%M%S%fZ}-{uuid.uuid4().hex}.json"
    # Only the normalized model/effort observation belongs here. Never persist a run or grant.
    observation = {k: sample["observation"].get(k) for k in ("source", "model", "effort", "observed_at")}
    safe = {k: sample[k] for k in ("requested", "observed", "discrepancies", "status", "host", "session_sha256")}
    _replace(folder / name, dict(item=item.id, action=action, at=when.isoformat(),
                                  evidence=dict(safe, observation=observation)))


def record_lock(work: Path, path: Path):
    """A process exit releases the OS lock. Keep the inode stable across attempts."""
    if work.parent.name == "work" and work.parent.parent.name == "sw-factory":
        records = work.parents[2]
        if (records / ".git").exists():
            common = run_git(records, "rev-parse", "--path-format=absolute", "--git-common-dir")
            key = hashlib.sha256(str(path.resolve()).encode()).hexdigest()
            path = Path(common) / "sw-factory" / "slots" / key
    return _lock(path)

