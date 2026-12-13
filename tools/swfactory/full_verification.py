"""Optional, item-local evidence for a complete passing full verification.

The gate holds the item's record lock across the entire attempt. Only an active
receipt is eligible for reuse. Publish it last so an interruption fails closed.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import platform
import sys
from pathlib import Path
from uuid import uuid4

import yaml

from swfactory import __version__
from swfactory.config import PROJECT_CONFIG, ConfigError, ProjectConfig, load_project_config
from swfactory.gitutil import GitError, run_git
from swfactory.locate import ProjectPaths
from swfactory.targets import read_targets, resolve_target_path, target_folder, target_settings
from swfactory.workitems import WORK_ROOT_GIT, WorkItem

RECEIPT = "full-verification.json"
REPORT = "full-verification.md"
SCOPE = "full"
_INPUT_ERRORS = (GitError, ConfigError, OSError, ValueError, yaml.YAMLError)


def retire(work: Path) -> None:
    """Make the previous receipt ineligible before starting a fresh run."""
    try:
        (work / RECEIPT).rename(work / f"full-verification.{uuid4().hex}.inactive")
    except FileNotFoundError:
        pass


def _hash(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _encode(data: dict) -> bytes:
    return json.dumps(data, sort_keys=True, separators=(",", ":"), allow_nan=False).encode("utf-8")


def _replace(path: Path, data: bytes) -> None:
    tmp = path.with_name(f".{uuid4().hex}.tmp")
    try:
        tmp.write_bytes(data)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)


def _sources() -> str:
    package = Path(__file__).resolve().parent
    return _hash(_encode({p.relative_to(package).as_posix(): _hash(p.read_bytes())
                          for p in package.rglob("*.py")}))


def _head(repo: Path, excluded: list[Path]) -> str:
    """Only skip work records and repositories independently checked by this gate."""
    top = Path(run_git(repo, "rev-parse", "--show-toplevel")).resolve()
    if top != repo:
        raise ValueError("target is not a repository root")
    status = run_git(repo, "--no-optional-locks", "status", "--porcelain=v1", "-z", "--no-renames",
                     "--untracked-files=all", "--ignore-submodules=none")
    for row in status.split("\0"):
        if row and not any((repo / row[3:]).is_relative_to(folder) for folder in excluded):
            raise ValueError("dirty checkout (including nonignored untracked files)")
    return run_git(repo, "rev-parse", "--verify", "HEAD")


def _identity(paths: ProjectPaths, item: WorkItem, cfg: ProjectConfig, target_gate: bool) -> dict:
    if not cfg.efficiency_environment:
        raise ValueError("missing or invalid efficiency.environment")
    records, root = paths.records.resolve(), paths.root.resolve()
    config = records / PROJECT_CONFIG
    if load_project_config(config) != cfg:
        raise ValueError("project configuration changed")
    names = [s.path for s in read_targets(item.path)]
    if target_gate and not names:
        raise ValueError("no recorded targets")
    if not target_gate and "." not in names:
        names.insert(0, ".")
    repos = {}
    for name in names:
        folder = target_folder(paths, name).resolve()
        if (resolve_target_path(root, name) != name or not folder.is_relative_to(root)
                or folder in repos.values()):
            raise ValueError("invalid or duplicate verification target")
        repos[name] = folder
    commands = {key: target_settings(cfg, key).verify_full for key in names}
    if not target_gate:
        commands["."] = cfg.verify_full
    if not all(commands.values()):
        raise ValueError("missing full verification command")
    work = records / WORK_ROOT_GIT if records == root else records
    heads = {}
    for name, repo in repos.items():
        nested = [p for p in repos.values() if p != repo and p.is_relative_to(repo)]
        if work != repo and work.is_relative_to(repo):
            nested.append(work)
        heads[name] = _head(repo, nested)
    return dict(version=1, scope=SCOPE, item=item.id, project=str(records), product=str(root),
                target_gate=target_gate, targets=names, heads=heads, commands=commands,
                project_command=cfg.verify_full, configuration=_hash(config.read_bytes()),
                rules=_hash((records / "REVIEW.md").read_bytes()), factory=__version__, sources=_sources(),
                os=platform.system(), os_version=platform.version(), hostname=platform.node(),
                interpreter=sys.executable, interpreter_version=sys.version,
                environment=_hash(_encode(cfg.efficiency_environment)))


def _receipt(identity: dict, report: bytes) -> bytes:
    payload = dict(identity, report_sha256=_hash(report))
    return _encode(dict(payload, checksum=_hash(_encode(payload))))


class Evidence:
    """Check one attempt under the caller's record lock and publication guard."""

    def __init__(self, paths: ProjectPaths, item: WorkItem, cfg: ProjectConfig, *, target_gate=None,
                 enabled=True, guard=contextlib.nullcontext):
        self.guard = guard
        self.started = False
        self.work = item.path
        self.inputs = (paths, item, cfg, cfg.layout == "beside" if target_gate is None else target_gate)
        self.reason = ""
        self.original = None
        if not enabled:
            self.identity = None
            return
        try:
            self.identity = _identity(*self.inputs)
        except _INPUT_ERRORS as exc:
            self.identity = None
            self.reason = str(exc) if type(exc) is ValueError else "verification inputs unavailable"

    def lookup(self) -> str | None:
        if self.identity is None:
            return None
        try:
            receipt = (self.work / RECEIPT).read_bytes()
            report = (self.work / REPORT).read_bytes()
            # Compare canonical bytes directly. This also rejects malformed or extra fields.
            if report and receipt == _receipt(self.identity, report):
                text = report.decode("utf-8")
                self.original = report
                return text
            self.reason = "verification inputs, receipt checksum or report digest differ"
        except (OSError, UnicodeError):
            self.reason = "missing or unreadable verification evidence"
        return None

    def before_command(self) -> bool:
        """Called only after repository checks and build permission, immediately before execution."""
        if self.original is not None:
            return True
        if not self.started:
            if (self.work / RECEIPT).exists():
                with self.guard():
                    self.retire()
            self.started = True
        return False

    def retire(self) -> None:
        retire(self.work)

    def _confirm(self, report: bytes) -> None:
        try:
            if (_identity(*self.inputs) == self.identity and
                    (self.work / REPORT).read_bytes() == report):
                return
        except _INPUT_ERRORS:
            pass
        raise ValueError("full verification inputs or evidence changed, run a fresh gate")

    def publish(self, report_text: str) -> bool:
        if self.identity is None:
            return False
        report = report_text.encode("utf-8")
        if not report or self.original is not None:
            raise ValueError("a fresh passing report is required")
        _replace(self.work / REPORT, report)
        self._confirm(report)
        _replace(self.work / RECEIPT, _receipt(self.identity, report))
        return True

    def confirm_reuse(self) -> None:
        if self.original is None:
            raise ValueError("missing verification evidence")
        active = self.work / RECEIPT
        expected = _receipt(self.identity, self.original)
        try:
            self._confirm(self.original)
            if active.read_bytes() == expected:
                return
        except (ValueError, OSError):
            # Never retire a successor's receipt.
            if active.is_file() and active.read_bytes() == expected:
                self.retire()
        raise ValueError("full verification inputs or evidence changed, run a fresh gate")
