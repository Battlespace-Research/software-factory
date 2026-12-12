"""Retain full verification failures under the gate's publication guard."""
from __future__ import annotations

import re
import sys

from swfactory import assessment_cli, assessments
from swfactory.sessions import Refused


def _failure_log(failed, commits):
    """One gate attempt covers every command. Keep unmodified output and exit status per command."""
    if len(failed) == 1 and set(failed[0][2]) == set(commits):
        status, data, targets = failed[0]
        ids = assessments.failure_ids(data) or ["verify-full"]
        return status, data, ids, None
    chunks, by_target = [], {}
    for n, (status, data, targets) in enumerate(failed, 1):
        prefix = f"group{n}"
        chunks.append(f"\n[{prefix}, targets {targets}, exit {status}, bytes {len(data)}]\n".encode())
        chunks.extend((data, b"\n"))
        for name in assessments.failure_ids(data) or ["verify-full"]:
            key = f"{prefix}::{name}"
            chunks.append(f"FAILED {key}\n".encode())
            by_target[key] = targets
    return failed[0][0], b"".join(chunks), list(by_target), by_target


class FailedChecks:
    def __init__(self, paths, item, *, milestone=None):
        self.paths = paths
        self.item = item
        self.before = self._snapshot()
        self.failed = []
        self.task = "gate"
        if milestone is not None:
            if item.track != "epic" or milestone < 1:
                raise Refused("--milestone requires an Epic and a positive milestone number")
            from swfactory.review_gate import latest_code
            task = latest_code(item.path)["artifact"]
            match = re.fullmatch(r"M([1-9]\d*)-T[1-9]\d*[a-z]?", task)
            if not match or int(match[1]) != milestone:
                raise Refused("milestone must match the latest reviewed task")
            self.task = "gate-m" + match[1]

    def _snapshot(self):
        commits = assessment_cli.tested_commits(self.paths, self.item)
        return commits, assessment_cli.tested_changes(self.paths, commits)

    def collect(self, status: int, data: bytes, targets=None):
        self.failed.append((status, data, targets or list(self.before[0])))

    def publish(self):
        if not self.failed:
            return
        if self.before != self._snapshot():
            raise Refused("tested checkout changed, cannot attribute the gate failures")
        commits, changes = self.before
        work = self.item.path
        folder = work.resolve() / "reviews"
        if folder.resolve() != folder:
            raise Refused("unexpected gate evidence destination")
        folder.mkdir(exist_ok=True)
        numbers = [int(p.stem.split("-")[-1]) for p in (work / "checks").glob(f"{self.task}-full-*.json")]
        stem = f"{self.task}-full-{max(numbers, default=0) + 1}"
        path = folder / f"{stem}.log"
        status, data, failed, targets = _failure_log(self.failed, commits)
        with path.open("xb") as log:
            log.write(data)
        relative = path.relative_to(self.paths.records).as_posix()
        assessments.save_capture(self.paths.records, self.item, stem, relative, status, failed, commits, changes,
                                 targets=targets)
        print(f"Failed check {relative} (exit {status}, IDs {failed})", file=sys.stderr)
