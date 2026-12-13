"""Read-only, per-group test selection. Commands are data, never executed here."""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import PurePosixPath

from swfactory.assignments import _decision
from swfactory.gitutil import GitError, run_git
from swfactory.targets import read_targets, resolve_target_path, target_folder, target_settings


def _changes(paths, target, targets, start, head):
    repo = target_folder(paths, target)
    prefix = PurePosixPath(target)
    nested = [PurePosixPath(other) for other in targets if prefix in PurePosixPath(other).parents]
    records = paths.records if paths.layout == "beside" else paths.records / "sw-factory" / "work"
    if records.is_relative_to(paths.root):
        nested.append(PurePosixPath(records.relative_to(paths.root)))

    def names(*args):
        raw = run_git(repo, "--no-optional-locks", *args)
        for name in raw.split("\0"):
            if name:
                path = prefix / name
                if not any(path.is_relative_to(child) for child in nested):
                    yield path.as_posix()

    # --no-renames exposes both paths, including when rename detection would be disabled.
    changed = set(names("ls-files", "--others", "--exclude-standard", "-z"))
    for interval in ((start, head), ("--cached", head), ()):
        changed.update(names("diff", "--no-renames", "--name-only", "-z", *interval, "--"))
    return sorted(changed)


def _text(value):
    return isinstance(value, str) and value.strip() and "\0" not in value


def _validate(data, targets):
    if not isinstance(data, dict) or not re.fullmatch(r"(?:M[1-9]\d*-)?T[1-9]\d*[a-z]?", str(data.get("task"))):
        raise ValueError("expected an ordinary task ID")
    if not isinstance(data.get("parallel", False), bool):
        raise ValueError("parallel must be boolean")
    base = data.get("base", {})
    if not isinstance(base, dict) or any(
        key not in targets or not isinstance(sha, str) or not re.fullmatch(r"[0-9a-fA-F]{40}", sha)
        for key, sha in base.items()
    ):
        raise ValueError("base must map known targets to full commit SHAs")
    names = set()
    for kind in ("parts", "focus"):
        rows = data.get(kind)
        if not isinstance(rows, list) or (kind == "parts" and not rows):
            raise ValueError("provide nonempty parts and an ordered focus list")
        for row in rows:
            if not isinstance(row, dict) or not all(
                isinstance(row.get(key), list) and row[key] for key in ("paths", "checks")
            ) or not all(map(_text, row["paths"])):
                raise ValueError(f"{kind} needs nonempty paths and checks")
            if kind == "parts":
                name = row.get("name")
                if not _text(name) or name in names:
                    raise ValueError("each part needs a unique name")
                names.add(name)
            for check in row["checks"]:
                if (not isinstance(check, dict) or not _text(check.get("target"))
                        or check["target"] not in targets or not _text(check.get("command"))):
                    raise ValueError("checks need a known target and nonblank command")


def _effort(data):
    risk = data.get("risk")
    risk = risk if isinstance(risk, dict) else {}
    ratings = [risk.get("complexity"), risk.get("impact")]
    shared = risk.get("shared")
    reasons = [f"complexity={ratings[0]}, impact={ratings[1]}, shared={shared}, parts={len(data['parts'])}"]
    if not isinstance(shared, bool) or any(r not in ("low", "medium") for r in ratings):
        reasons += ["Check for independent risks requiring separate groups.",
                    "Require cross-component acceptance checks."]
        return "comprehensive", reasons
    if ratings == ["low", "low"] and not shared and len(data["parts"]) == 1:
        return "lightweight", reasons
    return "standard", reasons


def _permission(item, cfg, ref):
    if not _text(ref):
        return False
    try:
        row = _decision(item.path, cfg, ref, active=True)
    except (ValueError, OSError):
        return False
    return row["decision"] == f"{row['approver']}: use focused checks for {item.id}"


def _compare(paths, cfg, targets, requested, fallback):
    base, heads, changed, gaps = {}, {}, {}, []
    for target in targets:
        base[target] = heads[target] = None
        repo = target_folder(paths, target)
        try:
            if (run_git(repo, "rev-parse", "--show-prefix") or not repo.resolve().is_relative_to(paths.root)):
                raise ValueError("expected a target repository")
            head = heads[target] = run_git(repo, "rev-parse", "HEAD")
            start = run_git(repo, "merge-base", cfg.base_branch, head) if fallback else requested.get(target)
            if not start or not re.fullmatch(r"[0-9a-fA-F]{40}", start):
                raise ValueError("missing group base")
            run_git(repo, "merge-base", "--is-ancestor", start, head)
            base[target] = start
            changed[target] = _changes(paths, target, targets, start, head)
        except (ValueError, GitError) as exc:
            gaps.append(f"{target}: comparison unavailable ({exc})")
    return base, heads, changed, gaps


def plan(paths, cfg, item, data):
    states = read_targets(item.path)
    targets = {state.path: state.start for state in states}
    if len(targets) != len(states) or any(resolve_target_path(paths.root, t) != t for t in targets):
        raise ValueError("invalid or duplicate target path")
    if not targets and paths.layout == "beside":
        raise ValueError("no recorded targets for this item")
    if not targets:
        targets["."] = None
    _validate(data, targets)
    level, reasons = _effort(data)
    base, heads, changed, gaps = _compare(paths, cfg, targets, data.get("base", targets),
                                          not states and "base" not in data)
    coverage, checks = {}, {}
    parts, focus = data["parts"], data["focus"]
    matched_parts, matched_focus = set(), set()
    for files in changed.values():
        for path in files:
            names = [part["name"] for part in parts if _matches(path, part)]
            indexes = [i for i, row in enumerate(focus) if _matches(path, row)]
            matched_parts.update(names)
            matched_focus.update(indexes)
            coverage[path] = {"parts": names, "focus": indexes}
            if not names or not indexes:
                gaps.append(f"{path}: missing part or focus mapping")
    if not coverage:
        gaps.append("no changed files")
    gaps.extend(f"{p['name']}: no matching files" for p in parts if p["name"] not in matched_parts)

    def add(check, why):
        key = check["target"], check["command"]
        checks.setdefault(key, dict(target=key[0], command=key[1], reasons=[]))["reasons"].append(why)

    for i, row in enumerate(focus):
        if i in matched_focus:
            for check in row["checks"]:
                add(check, f"focus {i}")
    if gaps or not _permission(item, cfg, data.get("quick_decision")):
        reasons.append("Quick required due to coverage gaps." if gaps else "No active substitution decision.")
        for target in targets:
            if gaps or changed.get(target):
                quick = target_settings(cfg, target).verify_quick if states else cfg.verify_quick
                if not _text(quick):
                    raise ValueError(f"{target}: required quick command missing")
                add(dict(target=target, command=quick), "quick")
    else:
        reasons.append(f"Complete coverage and {data['quick_decision']} authorize focused checks.")
    for part in parts:
        for check in part["checks"]:
            add(check, part["name"])
    return dict(task=data["task"], level=level, reasons=reasons, base=base, heads=heads,
                parts=parts, coverage=coverage, gaps=gaps, checks=list(checks.values()),
                schedule="parallel" if data.get("parallel") else "serial")


def _matches(path, row):
    return any(fnmatchcase(path, pattern) for pattern in row["paths"])
