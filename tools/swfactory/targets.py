"""Targets: the git repos a work item changes, switched to the item's local branch in their normal folders.

A target is the product root repo (path ``.``) or any repo below it, such as a submodule. Nothing here commits,
pushes, stashes or discards in a target; several sessions share one checkout, so a target is never switched away
from another item's branch. Every switch runs with ``submodule.recurse=false``: with the owner's git config saying
``true``, a switch of the root repo would move every submodule (another item's target among them) to a detached HEAD.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import yaml

from swfactory.config import ProjectConfig, TargetConfig, leaves_root, local_branch_name, normalize_target_path
from swfactory.gitutil import GitError, current_branch, ref_exists, run_git
from swfactory.locate import ProjectPaths
from swfactory.workitems import WorkItem

TARGETS_FILE = "targets.yaml"
_STRAY_LIMIT = 20
_SHORT = 10


@dataclass
class TargetState:
    """One entry of a work item's ``targets.yaml``."""

    path: str
    branch: str
    base: str
    start: str


@dataclass
class TargetCheck:
    """The result of checking one target: ``on`` is the branch checked out afterwards (None when detached), and
    ``stray`` holds ``<short sha> <subject>`` of each commit on the HEAD it found that the branch and every remote
    branch lack."""

    path: str
    ok: bool
    on: str | None
    detail: str
    stray: list[str]


def read_targets(work_dir: Path) -> list[TargetState]:
    """The entries of ``work_dir/targets.yaml`` (an empty list when the file does not exist)."""
    file = Path(work_dir) / TARGETS_FILE
    if not file.is_file():
        return []
    data = yaml.safe_load(file.read_text(encoding="utf-8")) or []
    if not isinstance(data, list):
        raise ValueError(f"{file}: expected a list of targets")
    states = []
    for entry in data:
        try:
            states.append(TargetState(**{key: str(entry[key]) for key in ("path", "branch", "base", "start")}))
        except (TypeError, KeyError):
            raise ValueError(f"{file}: each target needs path, branch, base and start") from None
    return states


def write_targets(work_dir: Path, states: list[TargetState]) -> None:
    rows = [{"path": s.path, "branch": s.branch, "base": s.base, "start": s.start} for s in states]
    text = yaml.safe_dump(rows, sort_keys=False, default_flow_style=False)
    (Path(work_dir) / TARGETS_FILE).write_text(text, encoding="utf-8", newline="\n")


def target_settings(cfg: ProjectConfig, path: str) -> TargetConfig:
    """The target's own settings, each falling back to the project's (``base_branch`` falls back to None)."""
    own = cfg.targets.get(normalize_target_path(path), TargetConfig())
    return TargetConfig(
        base_branch=own.base_branch,
        verify_quick=own.verify_quick if own.verify_quick is not None else cfg.verify_quick,
        verify_full=own.verify_full if own.verify_full is not None else cfg.verify_full,
        builds=own.builds if own.builds is not None else cfg.builds,
        design_notes=own.design_notes,
    )


def default_base(repo: Path, cfg: ProjectConfig, path: str) -> str:
    """The target's base branch: its setting, else the branch ``origin/HEAD`` names, else the project's."""
    own = target_settings(cfg, path).base_branch
    if own:
        return local_branch_name(own)
    try:
        named = run_git(repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
    except GitError:
        named = ""
    return named.removeprefix("origin/") or local_branch_name(cfg.base_branch)


def resolve_target_path(root: Path, path: str) -> str:
    """A target path as ``targets.yaml`` and ``targets:`` key it: relative to the product root, posix, normalized
    (``.`` for the root repo). An absolute path inside the product root becomes its relative path; an absolute path
    outside it, or a relative one that leaves it, raises ``ValueError`` naming the path."""
    text = path.strip()
    if Path(text).is_absolute() or text.replace("\\", "/").startswith("/"):
        try:
            relative = Path(text).resolve().relative_to(Path(root).resolve())
        except ValueError:
            raise ValueError(f"target path '{path}' is outside the product root {root}") from None
        return normalize_target_path(relative.as_posix())
    normal = normalize_target_path(text)
    if not text or leaves_root(normal):
        raise ValueError(f"target path '{path}' is not inside the product root; give it relative to {root}")
    return normal


def target_folder(paths: ProjectPaths, path: str) -> Path:
    return paths.root if path == "." else paths.root / path


def _require_repo_top(folder: Path, path: str) -> None:
    top = run_git(folder, "rev-parse", "--show-toplevel")
    if Path(top).resolve() != folder.resolve():
        raise GitError(f"target {path!r} is not the top of a git repo; its repo's top is {top}")


def _entry(item: WorkItem, path: str) -> TargetState:
    for state in read_targets(item.path):
        if state.path == path:
            return state
    raise ValueError(f"{item.id} has no target {path!r}; run `sw-factory target start {item.id} {path}` first")


def _prefix(item: WorkItem, branch: str) -> str:
    """The branch prefix a stored branch was made with: the branch minus its trailing ``<ID>-<slug>``."""
    return branch.removesuffix(f"{item.id}-{item.slug}")


def _switch(folder: Path, *args: str) -> None:
    """``git switch <args>`` in the target only, whatever ``submodule.recurse`` the owner's git config sets."""
    run_git(folder, "-c", "submodule.recurse=false", "switch", *args)


def _stray(folder: Path, branch: str) -> list[str]:
    """``<short sha> <subject>`` of each commit on HEAD that ``branch`` lacks and no remote branch has (newest first):
    the commits made while the target was away from the branch. Commits already on a remote are others' work, such
    as the ones a reset to a newer recorded commit leaves HEAD on."""
    listing = run_git(
        folder, "log", f"--max-count={_STRAY_LIMIT}", "--format=%H %s", f"{branch}..HEAD", "--not", "--remotes"
    )
    return [f"{sha[:_SHORT]} {subject}" for sha, _, subject in (line.partition(" ") for line in listing.splitlines())]


def _foreign(branch: str | None, prefix: str, own: str) -> bool:
    """Whether ``branch`` is another work item's branch: it carries the prefix and is not ``own``."""
    return bool(branch and prefix and branch.startswith(prefix) and branch != own)


def tracked_changes(repo: Path) -> list[str]:
    """``git status --porcelain`` lines of tracked files with changes, submodule pointers aside. Read-only: a plain
    ``git status`` may take ``index.lock`` to refresh the index while another session commits."""
    out = run_git(
        repo, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no", "--ignore-submodules=all"
    )
    return [line for line in out.splitlines() if line.strip()]


def start_target(
    paths: ProjectPaths, cfg: ProjectConfig, item: WorkItem, path: str, allow_dirty: bool = False
) -> TargetState:
    """Switch the target to the item's branch (cutting it from the base when new) and record it in targets.yaml."""
    path = resolve_target_path(paths.root, path)
    folder = target_folder(paths, path)
    _require_repo_top(folder, path)
    branch = f"{cfg.branch_prefix}{item.id}-{item.slug}"
    here = current_branch(folder)
    if _foreign(here, cfg.branch_prefix, branch):
        raise GitError(
            f"target {path!r} is on {here}, another work item's branch; finish that item or set it aside first"
        )
    stored = next((s for s in read_targets(item.path) if s.path == path), None)
    base = stored.base if stored else default_base(folder, cfg, path)
    if here != branch:
        changes = tracked_changes(folder)
        if changes and not allow_dirty:
            raise GitError(
                f"target {path!r} has tracked changes; commit them or set them aside first "
                f"(or pass --allow-dirty to carry them over):\n" + "\n".join(changes)
            )
        if ref_exists(folder, f"refs/heads/{branch}"):
            _switch(folder, branch)
        else:
            source = base if ref_exists(folder, f"refs/heads/{base}") else f"origin/{base}"
            _switch(folder, "-c", branch, source)
            stored = None
    if stored is not None:
        start = stored.start
    elif ref_exists(folder, f"refs/heads/{base}"):
        start = run_git(folder, "merge-base", base, "HEAD")
    else:
        start = run_git(folder, "rev-parse", "HEAD")
    state = TargetState(path, branch, base, start)
    others = [s for s in read_targets(item.path) if s.path != path]
    write_targets(item.path, [*others, state])
    return state


def check_target(paths: ProjectPaths, item: WorkItem, path: str, fix: bool = False) -> TargetCheck:
    """Whether the target is on the item's branch; with ``fix``, switch it back (never off another item's branch)."""
    path = resolve_target_path(paths.root, path)
    state = _entry(item, path)
    folder = target_folder(paths, path)
    here = current_branch(folder)
    if here == state.branch:
        return TargetCheck(path, True, here, "on the item's branch", [])
    if _foreign(here, _prefix(item, state.branch), state.branch):
        return TargetCheck(path, False, here, f"on {here}, another work item's branch; left alone", [])
    if not ref_exists(folder, f"refs/heads/{state.branch}"):
        return TargetCheck(path, False, here, f"branch {state.branch} does not exist", [])
    stray = _stray(folder, state.branch)
    where = here or "a detached HEAD"
    if not fix:
        return TargetCheck(path, False, here, f"on {where}, not {state.branch}", stray)
    try:
        _switch(folder, state.branch)
    except GitError as err:
        return TargetCheck(path, False, here, str(err), stray)
    return TargetCheck(path, True, state.branch, f"switched back from {where}", stray)


def finish_target(paths: ProjectPaths, item: WorkItem, path: str, delete_branch: bool = False) -> str:
    """Switch the target back to its base; with ``delete_branch``, delete the item's branch if it is merged."""
    path = resolve_target_path(paths.root, path)
    state = _entry(item, path)
    folder = target_folder(paths, path)
    here = current_branch(folder)
    if _foreign(here, _prefix(item, state.branch), state.branch):
        raise GitError(f"target {path!r} is on {here}, another work item's branch; not switching it away")
    _switch(folder, state.base)
    if delete_branch:
        run_git(folder, "branch", "-d", state.branch)
    return current_branch(folder) or state.base


def target_heads(paths: ProjectPaths, item: WorkItem) -> dict[str, str]:
    return {s.path: run_git(target_folder(paths, s.path), "rev-parse", "HEAD") for s in read_targets(item.path)}


def target_diff(paths: ProjectPaths, item: WorkItem) -> str:
    """Per target a ``### <path> (<start>..<head>)`` line and the diff from the start commit to HEAD."""
    sections = []
    for state in read_targets(item.path):
        folder = target_folder(paths, state.path)
        head = run_git(folder, "rev-parse", "HEAD")
        diff = run_git(folder, "diff", f"{state.start}..HEAD")
        sections.append(f"### {state.path} ({state.start[:_SHORT]}..{head[:_SHORT]})\n{diff}\n")
    return "\n".join(sections)
