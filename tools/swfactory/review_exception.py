"""Bind an owner decision to exactly the panel it authorizes."""
from __future__ import annotations

import hashlib
import os
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

from swfactory import assignments
from swfactory.document_revision import parse_revision
from swfactory.verdict import panel_path

HELP = ("Only for the latest complete final-round CHANGES with orchestration. Save "
        "reviews/disposition-<artifact>-r<N>.md and record the exact decision "
        "'<approver>: accept unresolved <artifact> r<N> <digest>' with a reason.")

HEADERS = tuple(f"Exception {key}" for key in
                ("verdict", "artifact", "identity", "round", "decision", "summary", "snapshot"))


def checksum(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


@dataclass(frozen=True)
class ExceptionRecord:
    artifact: str
    identity: str
    number: int
    decision: str
    digest: str

    @property
    def snapshot(self) -> str:
        return f"reviews/accepted/{self.digest}.md"

    def lines(self) -> list[str]:
        values = ("CHANGES", self.artifact, self.identity, str(self.number), self.decision, self.digest, self.snapshot)
        if any(not v or len(v.splitlines()) != 1 or v.strip() != v for v in values):
            raise ValueError("invalid exception field")
        return [f"{key}: {value}" for key, value in zip(HEADERS, values)]

    @classmethod
    def from_approval(cls, lines: list[str], artifact: str, rev: str) -> ExceptionRecord:
        """The complete group belongs immediately before the approval quote."""
        if artifact not in ("spec", "plan") or len(lines) != len(HEADERS):
            raise ValueError("unexpected or incomplete exception fields")
        parse_revision(rev)
        _, _, _, number, ref, digest, _ = [line.partition(": ")[2] for line in lines]
        if (not re.fullmatch("[1-9][0-9]*", number) or not re.fullmatch("D[0-9]+", ref)
                or not re.fullmatch("[a-f0-9]{64}", digest)):
            raise ValueError("invalid exception round, decision or checksum")
        record = cls(artifact, rev, int(number), ref, digest)
        if lines != record.lines():
            raise ValueError("exception fields differ from the approved document or expected format")
        return record


@dataclass(frozen=True)
class ReviewCheck:
    artifact: str
    number: int
    assignment: str
    identity: str
    summary: str
    policy: str
    targets: str
    decision: str = ""
    disposition: str = ""
    exception: ExceptionRecord | None = None

    def archive(self, work: Path) -> None:
        """Publish a complete immutable copy. A pre-existing copy must match byte for byte."""
        if not self.exception:
            return
        data = self.summary.encode("utf-8")
        target = work / self.exception.snapshot
        if checksum(data) != self.exception.digest or not target.resolve().is_relative_to(work.resolve()):
            raise ValueError("invalid exception snapshot")
        target.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent, delete=False) as stream:
            temp = Path(stream.name)
        try:
            temp.write_bytes(data)
            try:
                os.link(temp, target)
            except FileExistsError:
                pass
            if target.is_symlink() or target.read_bytes() != data:
                raise ValueError(f"conflicting exception snapshot {target.name}")
        finally:
            temp.unlink(missing_ok=True)


def file_digest(path: Path) -> str:
    return checksum(path.read_bytes()) if path.exists() else ""


def check_panel(work, cfg, row, result, summary: str, ref: str | None) -> ReviewCheck:
    """Use the same selection for vote validation, owner acceptance and evidence."""
    artifact, number = row["artifact"], row["round"]
    panel = panel_path(work, artifact, number)
    if result.verdict == "INCOMPLETE":
        raise ValueError(f"{artifact} panel is INCOMPLETE")
    if not panel.is_file() or panel.read_text(encoding="utf-8") != summary:
        raise ValueError(f"missing or stale panel {panel.name}. Combine the current round again.")
    root = work.parents[2]
    policy = assignments.digest([file_digest(root / name) for name in ("sw-factory.yaml", "REVIEW.md")])
    targets = file_digest(work / "targets.yaml")
    identity = str(row["revision"]) if artifact in ("spec", "plan") else row["identity"]
    common = (artifact, number, row["digest"], identity, summary, policy, targets)
    if result.verdict == "PASS":
        if ref is not None:
            raise ValueError("--accept-unresolved does not apply to PASS")
        return ReviewCheck(*common)
    if result.verdict != "CHANGES" or number < cfg.max_rounds or not ref:
        raise ValueError(f"{artifact} CHANGES requires last-round disposition and explicit owner acceptance")
    disposition = panel.with_name(f"disposition-{artifact}-r{number}.md")
    text = disposition.read_text(encoding="utf-8") if disposition.is_file() else ""
    if not text.strip():
        raise ValueError(f"write a disposition at reviews/{disposition.name}")
    decision = assignments.accepted(work, cfg, row, ref, summary=summary)
    record = ExceptionRecord(artifact, identity, number, ref, checksum(summary.encode()))
    return ReviewCheck(*common, assignments.digest(decision), checksum(text.encode()), record)
