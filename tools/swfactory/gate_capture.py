"""Retain each failed full verification under the same publication guard as the gate."""
from __future__ import annotations

import sys

from swfactory import assessment_cli, assessments
from swfactory.sessions import Refused


class FailedChecks:
    def __init__(self, paths, item):
        self.paths = paths
        self.item = item
        self.before = self._snapshot()
        self.failed = []

    def _snapshot(self):
        commits = assessment_cli.tested_commits(self.paths, self.item)
        return commits, assessment_cli.tested_changes(self.paths, commits)

    def collect(self, status: int, data: bytes):
        self.failed.append((status, data))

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
        numbers = [int(p.stem.split("-")[-1]) for p in (work / "checks").glob("gate-full-*.json")]
        for attempt, (status, data) in enumerate(self.failed, max(numbers, default=0) + 1):
            stem = f"gate-full-{attempt}"
            path = folder / f"{stem}.log"
            with path.open("xb") as log:
                log.write(data)
            failed = assessments.failure_ids(data) or ["verify-full"]
            relative = path.relative_to(self.paths.records).as_posix()
            assessments.save_capture(self.paths.records, self.item, stem, relative, status, failed, commits, changes)
            print(f"Failed check {relative} (exit {status}, IDs {failed})", file=sys.stderr)
