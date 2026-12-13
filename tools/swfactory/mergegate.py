"""The merge gate: what must hold before the owner merges a piece of work.

``run_gate`` runs six checks, always all of them so one report shows everything that is wrong:

1. ``base-merged``: the base branch is already merged into the branch being merged.
2. ``reviewed-commit``: HEAD is the commit the review panel passed (or later commits changed nothing but
   factory bookkeeping under ``sw-factory/work/``, or only took the base's files that the work does not change:
   a merge of the base after the review, or only changed other work items' files and the project's rule files,
   none of them this item's: F29), and no tracked file has uncommitted changes.
3. ``size-cap``: report additions and deletions, enforcing a cap only if set. Generated files, binaries and everything under
   ``sw-factory/work/`` (the factory's own specs, plans and notes, not product code) do not count. With ``single``
   branching the long-lived work branch is not measured against the base: only this item's own change is (F29).
4. ``id-unused-on-base``: no work folder on the base uses this work id (two branches took the same id). The
   item's own folder, ``<ID>-<slug>`` exactly, is not counted: an Epic merges once per milestone.
5. ``verify-full``: the project's full verify command passes; or, cited with ``verified``, an earlier run passed on
   a commit after which only documents changed, so the gate does not run it again (F27).
6. ``spot-check``: someone checked one acceptance criterion by hand and said so.

``write_gate_report`` writes the result to ``merge-gate.md`` in the work folder; its first line is
``GATE: PASS`` or ``GATE: FAIL`` and its second ``Commit: <HEAD>``, the commit the checks ran on. The gate only reads the repository and runs the verify command. It never
fetches: the base is read from ``origin/<base>`` when that ref exists (the skill fetches before it runs the
gate) and from the local ``<base>`` otherwise.
"""
from __future__ import annotations

import contextlib
import fnmatch
import os
import subprocess
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from swfactory.config import ProjectConfig
from swfactory.review_exception import ExceptionRecord
from swfactory.gitutil import GitError, current_branch, ref_exists, run_git
from swfactory.locate import ProjectPaths
from swfactory.panel import format_target_commits, parse_target_commits
from swfactory.paths import commits_by_item, is_document, is_rule_file
from swfactory.targets import TargetState, _foreign, read_targets, target_folder, target_settings, tracked_changes
from swfactory.workitems import WORK_ROOT_GIT, WorkItem, ids_in_use, with_letter_suffix

__all__ = [
    "GATE_FILE",
    "GateCheck",
    "GateReport",
    "render_gate_report",
    "run_gate",
    "run_gate_beside",
    "write_gate_report",
]

GATE_FILE = "merge-gate.md"

_REMOTE = "origin"
_VERIFY_TAIL_LINES = 40
_LISTED_PATHS = 5  # paths a detail names before it says "and N more"
_DASH = "—"  # between a check's result and its detail in the report


@dataclass(frozen=True)
class GateCheck:
    """One check: its name, whether it held, and a detail (the reason, or what was measured). A detail may
    run over several lines."""

    name: str
    ok: bool
    detail: str


@dataclass
class GateReport:
    """The checks in the order they ran, whether every one held, and the commit they ran on."""

    checks: list[GateCheck]
    ok: bool
    commit: str = ""
    exception: ExceptionRecord | None = None


# --------------------------------------------------------------------------- the base branch

@dataclass(frozen=True)
class _BaseRef:
    """A ref that stands for the base branch: the full ref name for git, and the short name for people."""

    full: str
    label: str


def _base_refs(repo: Path, base: str) -> list[_BaseRef]:
    """The refs of the base branch that exist, the remote copy first and then the local branch."""
    candidates = (
        _BaseRef(f"refs/remotes/{_REMOTE}/{base}", f"{_REMOTE}/{base}"),
        _BaseRef(f"refs/heads/{base}", base),
    )
    return [ref for ref in candidates if ref_exists(repo, ref.full)]


def _missing_base(base: str) -> tuple[bool, str]:
    return False, (
        f"the base branch '{base}' was not found (no {_REMOTE}/{base} and no local {base}); "
        "fetch it, or fix base_branch in sw-factory.yaml"
    )


# --------------------------------------------------------------------------- the checks (ok, detail)

def _base_merged(repo: Path, base: str, refs: list[_BaseRef]) -> tuple[bool, str]:
    if not refs:
        return _missing_base(base)
    ref = refs[0]  # origin/<base> when there is one; the skill fetched it just before
    # The base is merged when it is an ancestor of HEAD, that is when no commit is reachable from the base
    # but not from HEAD. That is what ``git merge-base --is-ancestor`` tests; counting the commits (rather
    # than reading an exit status) also says how far behind the branch is.
    behind = int(run_git(repo, "rev-list", "--count", f"HEAD..{ref.full}"))
    if behind:
        plural = "commit" if behind == 1 else "commits"
        return False, f"{ref.label} has {behind} {plural} that HEAD does not contain; merge {ref.label} in first"
    return True, f"HEAD contains {ref.label}"


def _modified_tracked_files(repo: Path) -> list[str]:
    """The tracked files with changes that are not committed (edited, staged, deleted, renamed); untracked
    files are not listed. A renamed or copied file is one entry, under its new path."""
    # ``--no-optional-locks`` keeps this read-only: a plain ``git status`` may refresh the index.
    status = run_git(repo, "--no-optional-locks", "status", "--porcelain", "-z", "--untracked-files=no")
    fields = status.split("\0")
    paths = []
    index = 0
    while index < len(fields):
        entry = fields[index]
        index += 1
        if len(entry) < 4:  # "XY <path>"; the empty field after the last NUL has none
            continue
        paths.append(entry[3:])
        if "R" in entry[:2] or "C" in entry[:2]:  # the old path follows as a field of its own
            index += 1
    return paths


def _name_paths(paths: list[str]) -> str:
    """The first few paths for a detail, then how many more there are."""
    listed = ", ".join(paths[:_LISTED_PATHS])
    return f"{listed} and {len(paths) - _LISTED_PATHS} more" if len(paths) > _LISTED_PATHS else listed


def _paths_changed_since(repo: Path, reviewed: str) -> list[str]:
    """Every path that differs between the commit ``reviewed`` and HEAD. ``--no-renames`` lists both the old and
    the new path of a move, so a product file moved into ``sw-factory/work/`` still shows up under its old name."""
    listing = run_git(repo, "diff", "--no-renames", "--name-only", "-z", f"{reviewed}..HEAD")
    return [path for path in listing.split("\0") if path]


def _changed_files(repo: Path, start: str, end: str) -> set[str]:
    listing = run_git(repo, "diff", "--no-renames", "--name-only", "-z", start, end)
    return {path for path in listing.split("\0") if path}


def _base_files(repo: Path, reviewed: str, base: _BaseRef, outside: list[str]) -> set[str]:
    """The product files changed since the review (``outside``) that only took the base's: each is now exactly as
    on the base (HEAD and the base do not differ there) and is not a file the work itself changes (between the
    reviewed commit and its merge-base with the base). For those, the work's own change is the one the panel passed,
    byte for byte, and what the base brought in is the base's own reviewed code; how the two fit together is the
    full verify's to show, which the gate runs."""
    differs_from_base = _changed_files(repo, base.full, "HEAD")
    fork = run_git(repo, "merge-base", base.full, reviewed)
    own = _changed_files(repo, fork, reviewed)
    return {path for path in outside if path not in differs_from_base and path not in own}


def _item_files(repo: Path, item_id: str) -> set[str]:
    """Every path a commit of this work item (its ``Factory-Work`` trailer names the item) has changed."""
    return {path for _, ids, paths in commits_by_item(repo, "HEAD") if item_id in ids for path in paths}


def _other_work(repo: Path, reviewed: str, item_id: str, outside: list[str]) -> dict[str, str]:
    """The paths changed since the review that belong to other work (F29), each with what it belongs to: a rule
    file of the project, or other work items whose commits alone changed it since the review. None of them may be a
    file this item's own commits change; a path also changed by a commit that names no work item is not other work."""
    if not outside:
        return {}
    own = _item_files(repo, item_id)
    changed_by: dict[str, set[str]] = {}
    unnamed: set[str] = set()
    for _, ids, paths in commits_by_item(repo, f"{reviewed}..HEAD"):
        for path in paths:
            if ids:
                changed_by.setdefault(path, set()).update(ids)
            else:
                unnamed.add(path)
    other: dict[str, str] = {}
    for path in outside:
        if path in own:
            continue
        if is_rule_file(path):
            other[path] = "rule file"
        elif path in changed_by and path not in unnamed and item_id not in changed_by[path]:
            other[path] = ", ".join(sorted(changed_by[path]))
    return other


def _since_the_review(
    repo: Path,
    head: str,
    reviewed: str,
    base: _BaseRef | None = None,
    item_id: str | None = None,
    work_root: str | None = WORK_ROOT_GIT,
) -> tuple[str | None, str | None]:
    """How HEAD relates to the reviewed commit: ``(problem, None)`` or ``(None, what to say when it is fine)``.

    Fine when they are the same commit, or when the reviewed commit is an ancestor of HEAD and the commits
    since changed only paths under ``sw-factory/work/``: the factory commits its bookkeeping (panel summaries, the
    tester report, progress notes, approvals, this gate's report) after a review has passed, and none of that
    is product code the panel would have to look at again. Also fine when the product files they changed only
    took the base's (``_base_files``): a merge of the base after the review, which needs no new review round; or
    belong to other work (``_other_work``): other work items' files and the project's rule files, none of them this
    item's (F29).

    ``work_root=None`` is for a target of the beside layout, which holds no factory bookkeeping: every path counts.
    """
    if head == reviewed:
        return None, f"HEAD {head[:12]} is the commit the panel passed"
    if int(run_git(repo, "rev-list", "--count", f"HEAD..{reviewed}")) != 0:  # the reviewed commit has commits HEAD lacks
        return (
            f"HEAD is {head[:12]} but the panel passed {reviewed[:12]}, which is not an ancestor of HEAD; "
            "run the panel again on HEAD",
            None,
        )
    later = int(run_git(repo, "rev-list", "--count", f"{reviewed}..HEAD"))
    outside = [path for path in _paths_changed_since(repo, reviewed) if not (work_root and path.startswith(work_root))]
    from_base = _base_files(repo, reviewed, base, outside) if outside and base is not None else set()
    other = _other_work(repo, reviewed, item_id, [p for p in outside if p not in from_base]) if item_id else {}
    if outside and all(path in from_base for path in outside):
        return None, (
            f"HEAD is {later} commit(s) after the reviewed commit; the {len(outside)} product file(s) they changed are "
            f"{base.label}'s, none of them changed by this work, so its own change is the one reviewed "
            f"(reviewed {reviewed[:12]}, HEAD {head[:12]})"
        )
    if outside and all(path in from_base or path in other for path in outside):
        parts = []
        if from_base:
            parts.append(f"{len(from_base)} are {base.label}'s, none of them changed by this work")
        if other:
            named = [f"{path} ({other[path]})" for path in outside if path in other]
            parts.append(f"{len(other)} belong to other work, none of them this item's: {_name_paths(named)}")
        return None, (
            f"HEAD is {later} commit(s) after the reviewed commit; of the {len(outside)} product file(s) they changed, "
            f"{'; '.join(parts)}; so its own change is the one reviewed (reviewed {reviewed[:12]}, HEAD {head[:12]})"
        )
    if outside:
        return (
            f"HEAD is {head[:12]}, {later} commit(s) after the reviewed commit {reviewed[:12]}, and they changed "
            f"{f'files outside {work_root}' if work_root else 'files'}: {_name_paths(outside)}; "
            "run the panel again on HEAD",
            None,
        )
    if not work_root:
        return None, (
            f"HEAD is {later} commit(s) after the reviewed commit, with the same files "
            f"(reviewed {reviewed[:12]}, HEAD {head[:12]})"
        )
    return None, (
        f"HEAD is {later} commit(s) after the reviewed commit; later changes are factory bookkeeping only "
        f"(reviewed {reviewed[:12]}, HEAD {head[:12]})"
    )


def _reviewed_commit(
    repo: Path, reviewed_commit: str, refs: list[_BaseRef] | None = None, item_id: str | None = None
) -> tuple[bool, str]:
    """HEAD is the commit the panel passed (see ``_since_the_review``), and no tracked file differs from HEAD:
    the full verify runs on the working tree, so an uncommitted change would let it pass on something that is
    not in the merged commit. Both kinds of failure are reported together."""
    head = run_git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    problems = []
    fine = None
    wanted = reviewed_commit.strip()
    if not wanted or wanted.startswith("-"):
        problems.append(f"{reviewed_commit!r} does not name the commit the panel passed")
    else:
        try:
            reviewed = run_git(repo, "rev-parse", "--verify", "--quiet", f"{wanted}^{{commit}}")
        except GitError:
            problems.append(f"the reviewed commit {wanted} is not a commit in this repository")
        else:
            problem, fine = _since_the_review(repo, head, reviewed, refs[0] if refs else None, item_id)
            if problem:
                problems.append(problem)
    modified = _modified_tracked_files(repo)
    if modified:
        problems.append(f"uncommitted changes in {len(modified)} tracked file(s): {_name_paths(modified)}")
    if problems:
        return False, "; ".join(problems)
    return True, f"{fine}; no uncommitted changes in tracked files"


def _changed_lines(numstat: str, generated: list[str]) -> tuple[int, int]:
    """Lines added and lines deleted in the output of ``git diff --numstat -z``, leaving out binary files,
    everything under ``sw-factory/work/`` (the factory's own artifacts are not product code, so the size cap
    does not count them) and paths that match a pattern in ``generated`` (``fnmatch`` globs; ``*`` also
    crosses ``/``).

    With ``-z`` a record is ``<added> TAB <deleted> TAB <path> NUL``, or for a rename or copy
    ``<added> TAB <deleted> TAB NUL <old path> NUL <new path> NUL``; the new path is the one that is matched.
    A binary file has ``-`` for both counts.
    """
    fields = numstat.split("\0")
    additions = deletions = 0
    index = 0
    while index < len(fields):
        record = fields[index]
        index += 1
        if not record:
            continue
        try:
            added, deleted, path = record.split("\t", 2)
            if not path:  # a rename or copy: the old and the new path are the next two fields
                path = fields[index + 1]
                index += 2
            if added == "-" and deleted == "-":
                continue
            added_count, deleted_count = int(added), int(deleted)
        except (ValueError, IndexError):
            raise GitError(f"cannot read the output of git diff --numstat: unexpected record {record!r}") from None
        left_out = path.startswith(WORK_ROOT_GIT) or any(fnmatch.fnmatchcase(path, pattern) for pattern in generated)
        if not left_out:
            additions += added_count
            deletions += deleted_count
    return additions, deletions


def _item_numstat(repo: Path, item_id: str) -> str | None:
    """``git diff --numstat -z`` of this item's own change on a long-lived work branch: from the commit before its
    first commit to HEAD, over the paths its own commits changed. None when no commit names the item."""
    commits = [(sha, paths) for sha, ids, paths in commits_by_item(repo, "HEAD") if item_id in ids]
    if not commits:
        return None
    paths = sorted({path for _, changed in commits for path in changed})
    first = commits[0][0]
    start = f"{first}^" if _has_parent(repo, first) else run_git(repo, "hash-object", "-t", "tree", "--stdin")
    if not paths:
        return ""
    return run_git(repo, "diff", "--numstat", "-z", "-M", start, "HEAD", "--", *paths)


def _has_parent(repo: Path, sha: str) -> bool:
    return len(run_git(repo, "rev-list", "--parents", "-n", "1", sha).split()) > 1


def _size_cap(repo: Path, cfg: ProjectConfig, refs: list[_BaseRef], item_id: str | None = None) -> tuple[bool, str]:
    if not refs:
        return _missing_base(cfg.base_branch)
    numstat = _item_numstat(repo, item_id) if cfg.branching == "single" and item_id else None
    if numstat is None:
        # ``base...HEAD`` is the change since the two diverged, so what the base gained since is not counted.
        # ``-M`` makes a moved file cost only its edits whatever the user's ``diff.renames`` says.
        numstat = run_git(repo, "diff", "--numstat", "-z", "-M", f"{refs[0].full}...HEAD")
        what = ""
    else:
        what = f"{item_id}'s own commits; "
    return _under_cap(_changed_lines(numstat, cfg.generated), cfg.size_cap, what)


def _under_cap(counts: tuple[int, int], cap: int | None, what: str = "") -> tuple[bool, str]:
    added, deleted = counts
    lines = added + deleted
    limit = "no cap" if cap is None else f"cap {cap}"
    measured = f"{what}{lines} lines ({limit}), {added} added, {deleted} deleted"
    if cap is None or lines <= cap:
        return True, measured
    return False, f"{measured}; split the work"


def _work_folders(repo: Path, ref: str) -> list[str]:
    """The names of the folders directly inside ``sw-factory/work/`` in the tree of ``ref``."""
    listing = run_git(repo, "ls-tree", "-z", ref, "--", WORK_ROOT_GIT)
    names = []
    for entry in listing.split("\0"):
        meta, _, path = entry.partition("\t")  # "<mode> <type> <object>" TAB "<path>"
        if meta.split()[1:2] == ["tree"]:
            names.append(path.rsplit("/", 1)[-1])
    return names


def _id_unused(repo: Path, cfg: ProjectConfig, item: WorkItem, refs: list[_BaseRef]) -> tuple[bool, str]:
    if not refs:
        return _missing_base(cfg.base_branch)
    prefix = f"{item.id}-"  # the dash keeps FEA-1 apart from FEA-12 and FEA-1b
    # This item's own folder, already merged by an earlier merge of the same item (an Epic merges once per
    # milestone), is not a clash; any other folder with the id is, whatever its slug.
    own = f"{item.id}-{item.slug}"
    found: dict[str, str] = {}  # folder name -> the first base ref it was seen on
    for ref in refs:  # the remote copy and the local branch: either one holding the id is a clash
        for folder in _work_folders(repo, ref.full):
            if folder.startswith(prefix) and folder != own:
                found.setdefault(folder, ref.label)
    if not found:
        return True, f"no other {WORK_ROOT_GIT}{item.id}-* folder than {own} on {' or '.join(ref.label for ref in refs)}"
    taken = ", ".join(f"{WORK_ROOT_GIT}{folder} on {label}" for folder, label in found.items())
    try:
        suggestion = f"; the next free id is {with_letter_suffix(item.id, ids_in_use(repo, cfg.base_branch))}"
    except (ValueError, GitError):
        suggestion = ""
    return False, f"{item.id} is already used by {taken}{suggestion}"


def _report_lines(text: str) -> list[str]:
    return text.replace("\r\n", "\n").removeprefix("\ufeff").split("\n")


def _earlier_run_passed(text: str, sha: str) -> str | None:
    """Why the report ``text`` does not show a full verify run that passed on ``sha``, or None when it does: a
    tester's or demo report (``RESULT: PASS``) or a verify note (``VERIFY: PASS``) that names the commit, or a merge
    gate report (``GATE: ...``, ``Commit: <sha>``) whose verify-full check ran and passed."""
    lines = _report_lines(text)
    first = lines[0].strip() if lines else ""
    if first in ("RESULT: PASS", "VERIFY: PASS"):
        return None if sha[:12] in text else f"it does not name the commit {sha[:12]}"
    if first.startswith("GATE: "):
        if len(lines) < 2 or lines[1].strip() != f"Commit: {sha}":
            return f"its Commit line is not {sha}"
        verify = next((line for line in lines if line.startswith("- verify-full: ")), "")
        if not verify.startswith(f"- verify-full: ok {_DASH} ") or verify.endswith(f"{_DASH} skipped") or "not run again" in verify:
            return "its verify-full check did not run and pass"
        return None
    return "its first line is not RESULT: PASS, VERIFY: PASS or a gate's GATE: line"


def _cited_run(repo: Path, report: str, sha: str) -> tuple[bool, str]:
    """The verify-full check when an earlier passing run is cited (F27): it passed on ``sha``, as ``report`` (a file
    git tracks) records, and only documents changed between ``sha`` and HEAD, so running it again would show nothing
    new."""
    path = Path(report)
    full = path if path.is_absolute() else repo / path
    try:
        relative = full.resolve().relative_to(Path(repo).resolve()).as_posix()
    except ValueError:
        return False, f"the cited report {report} is not in this repository"
    if not run_git(repo, "ls-files", "--", relative):
        return False, f"the cited report {relative} is not committed"
    try:
        text = full.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return False, f"cannot read the cited report {relative}: {err}"
    try:
        commit = run_git(repo, "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}")
    except GitError:
        return False, f"the cited commit {sha} is not a commit in this repository"
    why = _earlier_run_passed(text, commit)
    if why:
        return False, f"the cited report {relative} does not show a passing full run on {commit[:12]}: {why}"
    if int(run_git(repo, "rev-list", "--count", f"HEAD..{commit}")) != 0:
        return False, f"the cited commit {commit[:12]} is not an ancestor of HEAD"
    changed = sorted(_changed_files(repo, commit, "HEAD"))
    code = [path for path in changed if not is_document(path)]
    if code:
        return False, f"not only documents changed since {commit[:12]}, so run it again: {_name_paths(code)}"
    since = f"only documents changed since: {_name_paths(changed)}" if changed else "nothing changed since"
    return True, f"not run again: {relative} shows it passed on {commit}; {since}"


def _verify_full(
    repo: Path, cfg: ProjectConfig, run_verify: bool, builds_approved: bool, verified: tuple[str, str] | None = None,
    capture=None, evidence=None,
) -> tuple[bool, str]:
    if verified is not None:
        return _cited_run(repo, *verified)
    return _run_verify(cfg.verify_full, repo, cfg.builds, run_verify, builds_approved, "", capture, evidence)


def _run_verify(
    command: str | None, cwd: Path, builds: str, run_verify: bool, builds_approved: bool, label: str, capture=None,
    evidence=None,
) -> tuple[bool, str]:
    """Run a full verify ``command`` in ``cwd``. ``label`` names what it is for, in the message of a missing command."""
    if not run_verify:
        return True, "skipped"
    if builds == "ask" and not builds_approved:
        return False, "ask the owner before the full build"
    if command is None:
        return False, "no full verify command is set" + (f" for {label}" if label else "")
    if evidence is not None and evidence.before_command():
        return True, "reused full-verification.md (matching receipt, not run again)"
    try:
        done = subprocess.run(command, shell=True, cwd=cwd, stdin=subprocess.DEVNULL, capture_output=True)
    except OSError as err:
        return False, f"cannot run the verify command {command!r}: {err}"
    if capture and done.returncode:
        capture(done.returncode, done.stdout + done.stderr)
    output = (done.stdout + done.stderr).decode("utf-8", errors="replace")
    lines = [line.rstrip() for line in output.splitlines()]
    while lines and not lines[-1]:
        lines.pop()
    detail = "\n".join(lines[-_VERIFY_TAIL_LINES:]) if lines else f"exit {done.returncode}, no output"
    return done.returncode == 0, detail


def _spot_check(spot_check: str) -> tuple[bool, str]:
    text = spot_check.strip()
    if text:
        return True, text
    return False, "no acceptance criterion was spot-checked; say which one you checked and what you saw"


def _run_check(name: str, check: Callable[[], tuple[bool, str]]) -> GateCheck:
    """Run one check. A git problem fails that check, with git's message as the detail, instead of stopping the gate."""
    try:
        ok, detail = check()
    except GitError as err:
        return GateCheck(name, False, f"git failed: {err}")
    return GateCheck(name, ok, detail)


def run_gate(
    repo: Path,
    cfg: ProjectConfig,
    item: WorkItem,
    reviewed_commit: str,
    spot_check: str,
    run_verify: bool = True,
    builds_approved: bool = False,
    verified: tuple[str, str] | None = None,
    capture=None,
    evidence=None,
) -> GateReport:
    """Run every check for ``item`` in the project at ``repo`` (its root, with the branch to merge checked
    out) and return the report; a check that fails does not stop the ones after it.

    ``reviewed_commit`` is the commit the panel passed. ``run_verify=False`` skips the full verify command.
    With ``builds: ask`` in the project settings the command only runs when ``builds_approved`` is true.
    ``verified`` is ``(report, commit)``: an earlier full run that passed on ``commit``, which the gate checks and
    cites instead of running the command again (F27).
    A problem with the repository fails the check that hit it, with the reason as its detail.
    """
    repo = Path(repo)
    refs = _base_refs(repo, cfg.base_branch)
    try:
        head = run_git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    except GitError:
        head = ""
    checks = [
        _run_check("base-merged", lambda: _base_merged(repo, cfg.base_branch, refs)),
        _run_check("reviewed-commit", lambda: _reviewed_commit(repo, reviewed_commit, refs, item.id)),
        _run_check("size-cap", lambda: _size_cap(repo, cfg, refs, item.id)),
        _run_check("id-unused-on-base", lambda: _id_unused(repo, cfg, item, refs)),
        _run_check("verify-full", lambda: _verify_full(repo, cfg, run_verify, builds_approved, verified, capture, evidence)),
        _run_check("spot-check", lambda: _spot_check(spot_check)),
    ]
    return GateReport(checks, all(check.ok for check in checks), head)


# --------------------------------------------------------------------------- the gate with targets (beside layout)

def _target_reviewed(
    repo: Path, state: TargetState, item_id: str, wanted: str | None, refs: list[_BaseRef], prefix: str
) -> tuple[bool, str]:
    """The target is on the item's branch, its HEAD is the commit the panel passed for it (or later commits only
    took its base's files: ``_since_the_review``, F21), and no tracked file differs from HEAD (a submodule pointer
    does not count). A target the reviewed value does not name fails. A target off the branch fails, its HEAD not
    being the item's work: on a detached HEAD or a branch of no work item, with the command that puts it back; on
    another work item's branch (``prefix`` is the project's branch prefix), saying to ask the owner which item goes
    first, since that command never moves a target off it."""
    path = state.path
    if wanted is None:
        return False, f"the reviewed commit names no commit for {path}; run the panel again"
    head = run_git(repo, "rev-parse", "--verify", "HEAD^{commit}")
    problems = []
    fine = f"HEAD {head[:12]} is the commit the panel passed"
    here = current_branch(repo)
    if _foreign(here, prefix, state.branch):
        problems.append(
            f"{path} is on {here}, another work item's branch, not on {state.branch}; "
            "ask the owner which item goes first"
        )
    elif here != state.branch:
        problems.append(
            f"{path} is on {here or 'a detached HEAD'}, not on {state.branch}; run "
            f"`sw-factory target check {item_id} {path} --fix`, then the gate again"
        )
    elif wanted.startswith("-"):
        problems.append(f"{wanted!r} does not name the commit the panel passed")
    else:
        try:
            reviewed = run_git(repo, "rev-parse", "--verify", "--quiet", f"{wanted}^{{commit}}")
        except GitError:
            problems.append(f"the reviewed commit {wanted} is not a commit in {path}")
        else:
            problem, fine = _since_the_review(repo, head, reviewed, refs[0] if refs else None, None, work_root=None)
            if problem:
                problems.append(problem)
    modified = tracked_changes(repo)
    if modified:
        problems.append(f"uncommitted changes in {len(modified)} tracked file(s): {_name_paths([m[3:] for m in modified])}")
    if problems:
        return False, "; ".join(problems)
    return True, f"{fine}; no uncommitted changes in tracked files"


def _records_clean(records: Path) -> tuple[bool, str]:
    """No tracked file of the records home has uncommitted changes (untracked files, such as an earlier gate
    report, are fine)."""
    modified = tracked_changes(records)
    if modified:
        return False, f"uncommitted changes in {len(modified)} tracked file(s) of the records home: {_name_paths([m[3:] for m in modified])}"
    return True, "no uncommitted changes in tracked files of the records home"


def _id_unused_in_records(item: WorkItem) -> tuple[bool, str]:
    """Ids are allocated in the records home: no other folder under its ``sw-factory/work/`` (as the working
    folders are, committed or not) carries this item's id."""
    prefix = f"{item.id}-"  # the dash keeps FEA-1 apart from FEA-12
    others = sorted(
        entry.name for entry in item.path.parent.iterdir()
        if entry.is_dir() and entry.name.startswith(prefix) and entry.name != item.path.name
    )
    if others:
        return False, f"{item.id} is already used by {', '.join(WORK_ROOT_GIT + name for name in others)} in the records home"
    return True, f"no other {WORK_ROOT_GIT}{prefix}* folder than {item.path.name} in the records home"


def _target_size(repo: Path, cfg: ProjectConfig, base: str) -> tuple[bool, str]:
    refs = _base_refs(repo, base)
    if not refs:
        return _missing_base(base)
    numstat = run_git(repo, "diff", "--numstat", "-z", "-M", f"{refs[0].full}...HEAD")
    return _under_cap(_changed_lines(numstat, cfg.generated), cfg.size_cap)


def _as_listed(lines: list[str], commits: dict[str, str]) -> dict[str, str]:
    """``commits`` in the order the ``Commit:`` line of a gate report (``lines``) lists them, when it lists the same
    targets at the same commits: an earlier gate may have read ``targets.yaml`` in another order. Otherwise
    ``commits`` as they are."""
    value = lines[1].strip().removeprefix("Commit: ") if len(lines) > 1 else ""
    try:
        listed = parse_target_commits(value)
    except ValueError:
        return commits
    return listed if listed == commits else commits


def _cited_beside(
    paths: ProjectPaths, states: list[TargetState], report: str, cited: dict[str, str]
) -> tuple[bool, str]:
    """The verify-full check when an earlier passing run is cited (F27, per target): the report (under the records
    home) shows a full run that passed on ``cited``, the commit it tested in every target, and in each target that
    commit is an ancestor of HEAD and only documents changed since, so running it again would show nothing new."""
    path = Path(report)
    full = path if path.is_absolute() else paths.records / path
    try:
        relative = full.resolve().relative_to(Path(paths.records).resolve()).as_posix()
    except ValueError:
        return False, f"the cited report {report} is not in the records home"
    try:
        text = full.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as err:
        return False, f"cannot read the cited report {report}: {err}"
    names = [state.path for state in states]
    problems = [f"the cited commits name no commit for {name}" for name in names if name not in cited]
    problems += [
        f"the cited commits name {name}, which is not a target of the item" for name in cited if name not in names
    ]
    commits: dict[str, str] = {}
    for state in states:
        sha = cited.get(state.path)
        if sha is None:
            continue
        if not sha.startswith("-"):  # git would read it as an option
            with contextlib.suppress(GitError):
                commits[state.path] = run_git(
                    target_folder(paths, state.path), "rev-parse", "--verify", "--quiet", f"{sha}^{{commit}}"
                )
        if state.path not in commits:
            problems.append(f"the cited commit {sha} is not a commit in {state.path}")
    if problems:
        return False, "; ".join(problems)
    tested = format_target_commits(commits)
    lines = _report_lines(text)
    if lines[0].strip().startswith("GATE: "):
        reasons = [_earlier_run_passed(text, format_target_commits(_as_listed(lines, commits)))]
    else:  # a tester's or demo report, or a verify note, names each commit
        reasons = [_earlier_run_passed(text, sha) for sha in commits.values()]
    why = next((reason for reason in reasons if reason), None)
    if why:
        return False, f"the cited report {relative} does not show a passing full run on {tested}: {why}"
    since = []
    for state in states:
        repo = target_folder(paths, state.path)
        commit = commits[state.path]
        if int(run_git(repo, "rev-list", "--count", f"HEAD..{commit}")) != 0:
            problems.append(f"the cited commit {commit[:12]} is not an ancestor of HEAD in {state.path}")
            continue
        changed = sorted(_changed_files(repo, commit, "HEAD"))
        code = [name for name in changed if not is_document(name)]
        if code:
            problems.append(f"not only documents changed in {state.path} since {commit[:12]}: {_name_paths(code)}")
        elif changed:
            since.append(f"{state.path}: only documents changed since: {_name_paths(changed)}")
        else:
            since.append(f"{state.path}: nothing changed since")
    if problems:
        return False, f"{'; '.join(problems)}; run the full verify instead"
    return True, f"not run again: {relative} shows it passed on {tested}; {'; '.join(since)}"


def _verify_targets(
    paths: ProjectPaths, cfg: ProjectConfig, targets: list[str], run_verify: bool, builds_approved: bool,
    capture=None, evidence=None,
) -> list[GateCheck]:
    """``verify-full``: the full command of each target (its own setting, else the project's), run once per
    distinct command in the product root. The check is named ``verify-full`` when one command serves every
    target, and ``verify-full <paths>`` per command otherwise."""
    commands: dict[str | None, list[str]] = {}
    asks: dict[str | None, bool] = {}
    for path in targets:
        settings = target_settings(cfg, path)
        commands.setdefault(settings.verify_full, []).append(path)
        asks[settings.verify_full] = asks.get(settings.verify_full, False) or settings.builds == "ask"
    one_for_all = len(commands) == 1 and None not in commands
    checks = []
    for command, group in commands.items():
        # a target with no command fails on its own, so the report names each one
        for labelled in [[path] for path in group] if command is None else [group]:
            label = ", ".join(labelled)
            ok, detail = _run_verify(
                command, paths.root, "ask" if asks[command] else "allow", run_verify, builds_approved, label,
                (lambda status, data: capture(status, data, labelled)) if capture else None, evidence
            )
            checks.append(GateCheck("verify-full" if one_for_all else f"verify-full {label}", ok, detail))
    return checks


def run_gate_beside(
    paths: ProjectPaths,
    cfg: ProjectConfig,
    item: WorkItem,
    reviewed: str,
    spot_check: str,
    run_verify: bool = True,
    builds_approved: bool = False,
    verified: tuple[str, str] | None = None,
    capture=None,
    evidence=None,
) -> GateReport:
    """The gate for an item whose code is in the product's own repos (``targets.yaml``): the base, reviewed-commit
    and size checks run once per target (named ``<check> <path>``), the full verify once per distinct command, and
    ids are the records home's business. ``reviewed`` is the panel's ``<path>@<sha>, ...`` value; a value that is
    not that raises ``ValueError``. ``verified`` is ``(report, commits)``: an earlier full run, recorded in a report
    under the records home, that passed on ``commits``, a ``<path>@<sha>, ...`` value too (the same ``ValueError``
    otherwise), which the gate checks and cites instead of running the command again (F27, per target)."""
    wanted = parse_target_commits(reviewed)
    cited = parse_target_commits(verified[1]) if verified is not None else {}
    states = read_targets(item.path)
    checks: list[GateCheck] = []
    if not states:
        checks.append(GateCheck(
            "targets", False, f"{item.id} has no targets; run `sw-factory target start {item.id} <path>` first"))
    heads: dict[str, str] = {}
    for state in states:
        with contextlib.suppress(GitError):
            heads[state.path] = run_git(target_folder(paths, state.path), "rev-parse", "--verify", "HEAD^{commit}")
    for state in states:
        repo = target_folder(paths, state.path)
        refs = _base_refs(repo, state.base)
        checks.append(_run_check(f"base-merged {state.path}", lambda: _base_merged(repo, state.base, refs)))
    for state in states:
        repo = target_folder(paths, state.path)
        refs = _base_refs(repo, state.base)
        checks.append(_run_check(
            f"reviewed-commit {state.path}",
            lambda: _target_reviewed(repo, state, item.id, wanted.get(state.path), refs, cfg.branch_prefix),
        ))
    for state in states:
        repo = target_folder(paths, state.path)
        checks.append(_run_check(f"size-cap {state.path}", lambda: _target_size(repo, cfg, state.base)))
    checks.append(_run_check("records-clean", lambda: _records_clean(paths.records)))
    checks.append(_run_check("id-unused-on-base", lambda: _id_unused_in_records(item)))
    if states and verified is not None:
        checks.append(_run_check("verify-full", lambda: _cited_beside(paths, states, verified[0], cited)))
    elif states:
        checks.extend(_verify_targets(paths, cfg, [state.path for state in states], run_verify,
                                      builds_approved, capture, evidence))
    checks.append(_run_check("spot-check", lambda: _spot_check(spot_check)))
    commit = format_target_commits(heads) if states and len(heads) == len(states) else ""
    return GateReport(checks, all(check.ok for check in checks), commit)


# --------------------------------------------------------------------------- the report file

def render_gate_report(report: GateReport) -> str:
    """The text of ``merge-gate.md``: ``GATE: PASS`` or ``GATE: FAIL``, then a line per check
    (``- <name>: ok|FAIL — <detail>``) with the rest of a multi-line detail indented under it. It says PASS only
    if the report is ok and every check in it held."""
    passed = report.ok and all(check.ok for check in report.checks)
    lines = ["GATE: PASS" if passed else "GATE: FAIL"]
    if report.commit:
        lines.append(f"Commit: {report.commit}")
    for check in report.checks:
        first, *more = check.detail.splitlines() or [""]
        head = f"- {check.name}: {'ok' if check.ok else 'FAIL'}"
        lines.append(f"{head} {_DASH} {first.rstrip()}" if first.strip() else head)
        lines.extend(f"  {line}".rstrip() for line in more)
    if report.exception:
        lines.extend(["", "## Owner exception", *report.exception.lines()])
    return "\n".join(lines) + "\n"


def finish_verification(report: GateReport, evidence) -> None:
    """Publish under the gate's ownership guard. Only verification contributes to the receipt."""
    checks = [check for check in report.checks if check.name.split()[0] == "verify-full"]
    if evidence.original is not None:
        evidence.confirm_reuse()
        return
    detail = f"no reuse: {evidence.reason}"
    if checks and all(check.ok for check in checks):
        if evidence.publish(render_gate_report(GateReport(checks, True, report.commit))):
            detail = f"saved full-verification.md for reuse (fresh because {evidence.reason})"
    report.checks.append(GateCheck("reuse-full", True, detail))


def write_gate_report(work_dir: Path, report: GateReport) -> Path:
    """Write ``merge-gate.md`` in ``work_dir`` (UTF-8, LF line endings, replaced in one step so a reader never
    sees half a report) and return its path. Raises ``OSError`` if it cannot be written."""
    path = Path(work_dir) / GATE_FILE
    temp = path.with_name(f".{path.name}.{uuid.uuid4().hex}.tmp")
    try:
        with open(temp, "wb") as handle:
            handle.write(render_gate_report(report).encode("utf-8"))
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temp)
        raise
    return path
