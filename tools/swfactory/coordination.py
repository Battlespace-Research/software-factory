"""Optional shared claims. One Git ref serializes allocation, ownership and resource changes.

The ref has its own root commit. No checkout, index, merge, force replacement of a
divergent tip, or publication of product objects is needed.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import uuid
from datetime import datetime, timezone
from pathlib import Path

from swfactory.sessions import Refused
from swfactory.tracks import TRACK_PREFIX

REF = "refs/heads/sw-factory-coordination"
_LABEL = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}")
_ITEM = re.compile(r"(FIX|FEA|EPIC)-([0-9]+)[a-z]?")
_RETRIES = 8


def _item(name):
    parsed = _ITEM.fullmatch(name)
    if not parsed:
        raise ValueError("use the canonical work ID, for example FEA-2")
    return parsed[1], int(parsed[2])


def _key(run):
    if not isinstance(run, str) or not run.strip():
        raise Refused("missing SW_FACTORY_RUN for coordinated work")
    return hashlib.sha256(run.encode()).hexdigest()


def _unique(pairs):
    if len(dict(pairs)) != len(pairs):
        raise ValueError("duplicate registry key")
    return dict(pairs)


def _validate(state):
    if (not isinstance(state, dict) or set(state) != {"version", "numbers", "claims"}
            or type(state["version"]) is not int or state["version"] != 1
            or not isinstance(state["numbers"], dict) or not isinstance(state["claims"], dict)
            or set(state["numbers"]) != set(TRACK_PREFIX.values())
            or not all(type(n) is int and n >= 0 for n in state["numbers"].values())):
        raise ValueError("invalid registry")
    branches, resources, ids, items = set(), set(), set(), set()
    for item, row in state["claims"].items():
        if (not isinstance(row, dict) or set(row) - {"also"} != {"id", "machine", "branch", "resources", "at", "proof"}
                or not all(isinstance(v, str) and v for k, v in row.items() if k not in ("resources", "also"))
                or not re.fullmatch("[a-f0-9]{32}", row["id"]) or row["id"] in ids
                or not re.fullmatch("[a-f0-9]{64}", row["proof"])
                or not _LABEL.fullmatch(row["machine"]) or row["branch"] in branches
                or not isinstance(row.get("also", []), list) or not isinstance(row["resources"], list)
                or not all(isinstance(v, str) and _LABEL.fullmatch(v) for v in row["resources"])
                or sorted(set(row["resources"])) != row["resources"]
                or resources.intersection(row["resources"])):
            raise ValueError("invalid claim")
        for name in [item, *row.get("also", [])]:
            if not isinstance(name, str) or name in items:
                raise ValueError("duplicate or invalid work ID")
            items.add(name)
            if name != "intake":
                prefix, n = _item(name)
                if n > state["numbers"][prefix]:
                    raise ValueError("claim exceeds reserved number")
        ids.add(row["id"])
        branches.add(row["branch"])
        resources.update(row["resources"])


def _public(row):
    return {k: v for k, v in row.items() if k != "proof"}


class Registry:
    def __init__(self, repo: Path, remote: str, *, target_branch=None):
        if not _LABEL.fullmatch(remote):
            raise ValueError("coordination requires a named Git remote")
        self.repo, self.remote = Path(repo), remote
        self.target_branch = target_branch
        # Check both directions. A push URL pointing at a fork would split ownership.
        read = self._git("remote", "get-url", "--all", remote).splitlines()
        write = self._git("remote", "get-url", "--push", "--all", remote).splitlines()
        if len(read) != 1 or read != write:
            raise Refused("coordination requires one matching fetch and push URL")

    def _git(self, *args, data=None):
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GIT_NO_REPLACE_OBJECTS="1")
        for role in ("AUTHOR", "COMMITTER"):
            env["GIT_" + role + "_NAME"] = "Software Factory"
            env["GIT_" + role + "_EMAIL"] = "factory@localhost"
        try:
            result = subprocess.run(["git", *args], cwd=self.repo, env=env, input=data or b"",
                                    capture_output=True, timeout=60, check=True)
            return result.stdout.decode("utf-8").rstrip("\r\n")
        except (OSError, UnicodeError, subprocess.SubprocessError):
            # Git diagnostics can include URLs with credentials.
            operation = args[2] if args[0] == "-c" else args[0]
            raise Refused(f"coordination Git {operation} failed for {self.remote}. "
                          "Check remote access and inspect coordination status before retrying.") from None

    def _tip(self):
        line = self._git("ls-remote", "--refs", self.remote, REF)
        if not line:
            return ""
        oid, sep, ref = line.partition("\t")
        if not sep or ref != REF or not re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", oid):
            raise Refused("invalid coordination ref")
        return oid

    def _fetch(self, oid):
        # Always read the live remote tip. Reuse only objects identified by that exact hash.
        if self._git("cat-file", "--batch-check=%(objecttype)", data=(oid + "\n").encode()) == "commit":
            return
        self._git("fetch", "--quiet", "--no-prune", "--no-auto-maintenance", "--no-tags", "--no-write-fetch-head",
                  "--no-recurse-submodules", "--refmap=", self.remote, oid)

    def existing_items(self, branches, prefixes):
        """Read live heads on first setup, even for a shallow or single-branch checkout."""
        for line in self._git("ls-remote", "--heads", self.remote).splitlines():
            oid, ref = line.split("\t")
            branch = ref.removeprefix("refs/heads/")
            for prefix in prefixes:
                if branch.startswith(prefix):
                    yield branch.removeprefix(prefix)
            if branch in branches:
                self._fetch(oid)
                names = self._git("ls-tree", "-z", "--name-only", oid, "--", "sw-factory/work/")
                for entry in names.split("\0"):
                    yield entry.rsplit("/", 1)[-1]

    def _read(self):
        oid = self._tip()
        if not oid:
            raise Refused("coordination ref missing. Check the remote before first-time coordination init")
        self._fetch(oid)
        if not re.fullmatch(r"100644 blob [a-f0-9]+\tregistry.json", self._git("ls-tree", oid)):
            raise Refused("unexpected contents on coordination ref")
        raw = self._git("cat-file", "blob", oid + ":registry.json")
        try:
            state = json.loads(raw, object_pairs_hook=_unique)
            _validate(state)
        except (ValueError, RecursionError):
            raise Refused("invalid coordination data. Do not reinitialize") from None
        return oid, state

    def _publish(self, parent, state, action):
        _validate(state)
        payload = json.dumps(state, sort_keys=True, indent=2).encode() + b"\n"
        blob = self._git("hash-object", "-w", "--stdin", data=payload)
        tree = self._git("mktree", data=f"100644 blob {blob}\tregistry.json\n".encode())
        # Same-second reservations can have identical parents, trees and author dates.
        # Unique commits prevent the losing push looking like an up-to-date success.
        parents = ["-p", parent] if parent else []
        commit = self._git("commit-tree", tree, *parents, "-m", f"Factory coordination: {action} {uuid.uuid4().hex} [skip ci]")
        try:
            # Compare the exact parent, including absence on init. Only append a child.
            self._git("-c", f"remote.{self.remote}.mirror=false", "push", "--quiet",
                      "--no-follow-tags", "--recurse-submodules=no", f"--force-with-lease={REF}:{parent}",
                      self.remote, f"{commit}:{REF}")
        except Refused:
            tip = self._tip()
            if tip == parent:
                raise
            if tip != commit:
                return False
        return True

    def initialize(self, numbers):
        if self._tip():
            raise Refused("coordination already initialized")
        state = dict(version=1, numbers=numbers, claims={})
        if not self._publish("", state, "initialize"):
            raise Refused("another machine initialized coordination")
        return state

    def _update(self, action, change):
        for _ in range(_RETRIES):
            oid, state = self._read()
            result = change(state)
            if self._publish(oid, state, action):
                return result
        raise Refused("coordination busy. Inspect status and retry")

    def status(self):
        _, state = self._read()
        return dict(state, claims={k: _public(v) for k, v in state["claims"].items()})

    def reserve(self, prefix, minimum, *, intake_run=None, owner_run=None):
        def change(state):
            n = max(minimum, state["numbers"][prefix] + 1)
            item = f"{prefix}-{n}"
            state["numbers"][prefix] = n
            if owner_run:
                # A custom launcher can already hold the records branch during intake.
                row = next((r for r in state["claims"].values()
                            if r["proof"] == _key(owner_run) and r["branch"] == self._branch()), None)
                if not row:
                    raise Refused("missing or stale shared intake claim")
                row.setdefault("also", []).append(item)
            elif intake_run:
                self._claim(state, item, "intake", [], intake_run)
            return item
        return self._update("reserve " + prefix, change)

    def _branch(self):
        if self.target_branch:
            return self.target_branch
        ref = self._git("symbolic-ref", "HEAD")
        if not ref.startswith("refs/heads/") or ref == REF:
            raise Refused("select a work branch before claiming an item")
        return ref.removeprefix("refs/heads/")

    def acquire(self, item, machine, resources, run, *, also=()):
        return self._update("acquire " + item, lambda s: self._claim(s, item, machine, resources, run, also))

    def _claim(self, state, item, machine, resources, run, also=()):
        names = [item, *also]
        if len(set(names)) != len(names):
            raise ValueError("duplicate work ID")
        for name in names:
            if name != "intake":
                prefix, number = _item(name)
                state["numbers"][prefix] = max(number, state["numbers"][prefix])
        if not machine or not _LABEL.fullmatch(machine) or not all(_LABEL.fullmatch(r) for r in resources):
            raise ValueError("use --machine or SW_FACTORY_MACHINE and simple labels for shared resources")
        row = dict(id=uuid.uuid4().hex, machine=machine, resources=sorted(set(resources)),
                   branch=self._branch(), at=datetime.now(timezone.utc).isoformat(), proof=_key(run))

        if also:
            row["also"] = list(also)
        for other, held in state["claims"].items():
            common = set(resources).intersection(held["resources"])
            overlap = set(names).intersection([other, *held.get("also", [])])
            if overlap:
                reason = sorted(overlap)[0]
            elif held["branch"] == row["branch"]:
                reason = "branch " + row["branch"]
            elif common:
                reason = "resource " + sorted(common)[0]
            else:
                continue
            raise Refused(f"{reason} already claimed by {held['machine']} for {other}")
        state["claims"][item] = row
        return _public(row)

    def _owned(self, state, item, run):
        row = next((r for primary, r in state["claims"].items()
                    if item == primary or item in r.get("also", [])), None)
        if not row or row["proof"] != _key(run):
            raise Refused(f"{item}: missing or stale shared claim")
        return row

    def check(self, item, run):
        row = self._owned(self._read()[1], item, run)
        if row["branch"] != self._branch():
            raise Refused(f"{item} is claimed on branch {row['branch']}")
        return _public(row)

    def release(self, item, run):
        def change(state):
            row = self._owned(state, item, run)
            if item not in state["claims"]:
                raise Refused("release the claim using its primary work ID")
            del state["claims"][item]
            return _public(row)
        return self._update("release " + item, change)

    def recover(self, item, expected, *, confirmed, drained):
        if item != "intake":
            _item(item)
        if not confirmed or not drained:
            raise Refused("confirm the owner's decision and that all work has stopped")
        def change(state):
            if state["claims"].get(item, {}).get("id") != expected:
                raise Refused("the expected claim is no longer current")
            return _public(state["claims"].pop(item))
        return self._update("recover " + item, change)
