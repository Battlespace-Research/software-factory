"""Immutable failed-attempt records and validation of independent explanations.

An assessment has no status transition, retry flag or gate-writing capability.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path

from swfactory.assessment_identity import parse, path_for, read, require, reviewer_binding, reviewer_id
from swfactory.assignments import digest, read_round, save_implementation
from swfactory.config import PROJECT_CONFIG, load_project_config
from swfactory.gitutil import GitError, run_git
from swfactory.locate import find_project
from swfactory.sessions import Refused
from swfactory.targets import read_targets, resolve_target_path, target_folder

CLASSES = ("regression", "unrelated", "environment", "inconclusive")
EXPECTED = "sw-factory/baseline/expected-failures.md"
TASK = r"(?:M[1-9]\d*-)?T[1-9]\d*[a-z]?"


def key(track, task, kind, attempt):
    if kind == "full":
        valid = task == "gate" or (track == "epic" and re.fullmatch(r"gate-m[1-9]\d*", task))
    else:
        valid = kind in ("quick", "acceptance") and re.fullmatch(TASK, task)
    if not valid or type(attempt) is not int or attempt < 1:
        raise ValueError("expected a task for quick/acceptance or gate or Epic gate-mN for full, and attempt >= 1")
    return f"{task}-{kind}-{attempt}"


def encode(obj):
    return json.dumps(obj, indent=2, ensure_ascii=False, allow_nan=False).encode("utf-8")


def write(path, obj, *, replace=False):
    """Create without overwriting any failure, evidence or final assessment."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{uuid.uuid4().hex}.tmp")
    try:
        tmp.write_bytes(encode(obj))
        if replace:
            tmp.replace(path)
        else:
            os.link(tmp, path)
    except FileExistsError as err:
        raise Refused(f"{path.name} already exists") from err
    finally:
        tmp.unlink(missing_ok=True)


def evidence_file(records, raw):
    require(isinstance(raw, str) and raw and ":" not in raw and "\\" not in raw
            and not Path(raw).is_absolute() and ".." not in Path(raw).parts, "expected a records-relative file")
    path = (records / raw).resolve()
    require(path.is_relative_to(records.resolve()) and path.is_file(), f"missing or unsafe evidence file {raw}")
    require("approvals" not in (part.casefold() for part in path.relative_to(records.resolve()).parts),
            "an approval cannot be used as a test log")
    return path


def source(records, raw):
    path = evidence_file(records, raw)
    return dict(path=raw, sha256=hashlib.sha256(path.read_bytes()).hexdigest())


def _includes(text, test):
    return re.search(rf"(?<![\w.\[\]-])(?<!::){re.escape(test)}(?![\w.\[\]-]|::)", text) is not None


def decode(data):
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        return data.decode("utf-16", errors="replace")
    return data.decode("utf-8-sig", errors="replace")


def failure_ids(data):
    """Preserve the full pytest node ID, including whitespace inside parameters."""
    ids = {}
    for raw in decode(data).splitlines():
        line = raw.rstrip()
        match = re.match(r"^(?:FAILED|FAIL:|ERROR) ([^\s(].*)", line)
        if match:
            marker = match[1]
            # A pytest summary may have a path with spaces and diagnostics after the final parameter.
            parameter = re.match(r"^(.*?\[.*?\])(?:\s+-\s+|$)", marker)
            if parameter:
                name = parameter[1]
            elif "::" in marker:
                name = marker.partition(" - ")[0]
            else:
                name = marker.split()[0]
            ids[name] = None
        elif match := re.fullmatch(r"(\S+(?:\[.*\])?) failed", line):
            ids[match[1]] = None
    return list(ids)


def capture_path(work, stem):
    root = work.resolve() / "checks"
    path = root / f"{stem}.json"
    require(path.parent == root and path.resolve() == path, "invalid capture location")
    return path


def validate_inventory(failed):
    require(isinstance(failed, list) and all(isinstance(name, str) and name.strip() for name in failed)
            and len(failed) == len(set(failed)), "invalid failure inventory")


def _raw_id(name, group):
    prefix, separator, raw = name.partition("::")
    if separator and (prefix in group or re.fullmatch(r"group[1-9][0-9]*", prefix)):
        return raw
    return name


def save_capture(records, item, stem, result, exit_code, failed, commits, changes, *,
                 targets=None, runner_inventory=False):
    """Write once, at completion of the authorized check or tester invocation."""
    task, kind, attempt = stem.rsplit("-", 2)
    require(key(item.track, task, kind, int(attempt)) == stem, "invalid attempt")
    raw = evidence_file(records, result)
    require(raw.is_relative_to(item.path.resolve()), "check output must belong to this item")
    data = raw.read_bytes()
    validate_inventory(failed)
    require(type(exit_code) is int, "invalid exit code")
    require(commits and commits.keys() == changes.keys(), "incomplete tested revision map")
    expected = set(failed)
    if targets is not None:
        require(isinstance(targets, dict) and set(targets) == expected, "incomplete failure-to-target map")
        for name, group in targets.items():
            group = [group] if isinstance(group, str) else group
            require(isinstance(group, list) and group and all(isinstance(t, str) and t in commits for t in group),
                    "unknown failure target")
            expected.add(_raw_id(name, group))
    if exit_code:
        require(failed and (runner_inventory or set(failure_ids(data)) <= expected),
                "missing failures, emit a complete JSON array in SW_FACTORY_FAILURES_FILE")
    record = dict(item=item.id, task=task, kind=kind, attempt=int(attempt), exit_code=exit_code,
                  result=dict(path=result, sha256=hashlib.sha256(data).hexdigest()),
                  failed=failed, commits=commits, changes=changes)
    if runner_inventory:
        record["runner_inventory"] = True
    if targets is not None:
        record["targets"] = targets
    record["digest"] = digest(record)
    write(capture_path(item.path, stem), record)
    return record


def check_capture(work, stem, failure):
    path = capture_path(work, stem)
    require(path.is_file(), "missing capture for this failed check")
    record = read(path)
    checksum = record.pop("digest", None)
    require(checksum == digest(record) and checksum == failure.get("capture", checksum)
            and all(record.get(k) == failure[k] for k in
                    ("item", "task", "kind", "attempt", "exit_code", "result", "commits", "changes"))
            and sorted(record.get("failed", [])) == sorted(failure["failed"]),
            "capture does not match this attempt, failures, log or tested revisions")
    return checksum


def _base_history(records, work, commits, target, commit):
    """The baseline must precede the recorded task start on the tested target."""
    require(target in commits, "select the applicable --baseline-target from the tested targets")
    project = find_project(records)
    folder = target_folder(project, resolve_target_path(project.root, target))
    starts = {entry.path: entry.start for entry in read_targets(work)}
    require(not starts or target in starts, "baseline target is absent from the task")
    try:
        if starts:
            anchor = starts[target]
            require(re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", anchor)
                    and run_git(folder, "merge-base", anchor, commits[target]) == anchor,
                    "recorded target start is not in the tested history")
        else:
            base = load_project_config(records / PROJECT_CONFIG).base_branch
            anchor = run_git(folder, "merge-base", "--", base, commits[target])
        require(run_git(folder, "merge-base", commit, anchor) == commit,
                "baseline revision is outside the target base history")
    except GitError as err:
        raise Refused("cannot establish the baseline revision in the target base history") from err


def _baseline_id(test, targets, target):
    if not targets:
        return test
    group = targets.get(test, [])
    group = [group] if isinstance(group, str) else group
    return _raw_id(test, group) if target in group else None


def note_failure(records, item, args, row, commits, changes, role):
    stem = key(item.track, args.task, args.kind, args.attempt)
    actual = args.assignment_task or args.task
    require(re.fullmatch(TASK, actual) and actual == row["artifact"], "missing saved implementing task")
    if args.kind != "full":
        require(args.task == actual, "failure is for a different task")
    elif args.task.startswith("gate-m"):
        require(actual.startswith("M" + args.task[6:] + "-"), "wrong milestone assignment")
    require(args.exit_code != 0 and bool(args.implementer_session.strip()), "need a failed run and implementing session")
    require(args.failed and all(s.strip() for s in args.failed) and len(args.failed) == len(set(args.failed)),
            "empty or duplicate failed IDs")
    raw = evidence_file(records, args.result)
    require(raw.is_relative_to(item.path.resolve()) and not raw.name.lower().endswith(
                ("-assessment.json", "-proposal.json", "-failure.json", "-dispatch.json")),
            "save the failed output in this work item")
    reviewer_binding(row, role)
    inventory = capture_path(item.path, stem)
    require(inventory.is_file(), "missing capture for this failed check")
    targets = read(inventory).get("targets")
    target = getattr(args, "baseline_target", None)
    baseline = None
    if args.baseline or args.base_commit or target:
        require(args.baseline and re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", args.base_commit or ""),
                "a saved baseline needs its result and full base commit")
        base = evidence_file(records, args.baseline)
        data = base.read_bytes()
        headers = re.findall(r"(?im)^(?:base[ \t]+)?commit[: \t]+([0-9a-f]{40}(?:[0-9a-f]{24})?)[ \t]*$",
                             decode(data).replace("\r\n", "\n"))
        require(base != raw and not base.name.lower().endswith(("-proposal.json", "-dispatch.json"))
                and headers == [args.base_commit],
                "baseline must identify a single base commit")
        if target is None and len(commits) == 1:
            target = next(iter(commits))
        require(commits.get(target) != args.base_commit, "baseline duplicates the tested target commit")
        _base_history(records, item.path, commits, target, args.base_commit)
        names = {_baseline_id(test, targets, target) for test in args.failed}
        require(set(failure_ids(data)).intersection(names), "baseline has no matching failed ID")
        baseline = dict(source(records, args.baseline), commit=args.base_commit, target=target)
    elif (records / EXPECTED).exists():
        baseline = source(records, EXPECTED)
    failure = dict(role=role, item=item.id, task=args.task, kind=args.kind, attempt=args.attempt,
                   author=row["author"], implementer_session=args.implementer_session, assignment=row["digest"],
                   artifact=actual, round=row["round"], commits=commits, changes=changes,
                   exit_code=args.exit_code, failed=args.failed,
                   result=source(records, args.result), baseline=baseline, targets=targets,
                   inventory=source(records, inventory.relative_to(records.resolve()).as_posix()))
    path = path_for(item.path, stem, "failure")
    failure["capture"] = check_capture(item.path, stem, failure)
    failure["digest"] = digest(failure)
    if row["round"] == 0:
        save_implementation(item.path, row)
    write(path, failure)
    return path


def check_failure(records, item, args, commits, changes):
    stem = key(item.track, args.task, args.kind, args.attempt)
    failure = read(path_for(item.path, stem, "failure"))
    require(failure.pop("digest", None) == digest(failure), "failure record changed")
    require((failure["item"], failure["task"], failure["kind"], failure["attempt"], failure["commits"])
            == (item.id, args.task, args.kind, args.attempt, commits), "stale failure or tested revisions")
    require(failure.get("changes") == changes, "tested working tree changed")
    check_capture(item.path, stem, failure)
    require(not path_for(item.path, stem, "assessment").exists(), "already assessed")
    require(stem in _current_failures(item.path), "superseded failed attempt")
    if failure["baseline"] and "commit" in failure["baseline"]:
        _base_history(records, item.path, commits, failure["baseline"]["target"], failure["baseline"]["commit"])
    for file in (failure["result"], failure["baseline"], failure.get("inventory")):
        if file:
            require(source(records, file["path"])["sha256"] == file["sha256"], "result or baseline changed")
    return failure


def _reference(records, failure, ref, test):
    require(isinstance(ref, dict) and set(ref) in ({"path", "lines"}, {"path", "test_id"}),
            "cite a file and either a test ID or a line range")
    inventory = failure.get("inventory")
    allowed = [f["path"] for f in (failure["result"], failure["baseline"], inventory) if f]
    require(ref["path"] in allowed, "evidence must be this attempt or a matching baseline")
    text = decode(evidence_file(records, ref["path"]).read_bytes())
    if inventory and ref["path"] == inventory["path"]:
        receipt = parse(text)
        require(ref.get("test_id") == test and test in receipt.get("failed", [])
                and receipt.pop("digest", None) == digest(receipt) == failure["capture"],
                "cite the exact failed ID from this capture")
        return
    if "lines" in ref:
        span = ref["lines"]
        lines = text.splitlines()
        require(isinstance(span, list) and len(span) == 2 and all(type(i) is int for i in span)
                and 1 <= span[0] <= span[1] <= len(lines), "invalid evidence range")
        text = "\n".join(lines[span[0] - 1:span[1]])
    else:
        require(ref["test_id"] == test, "wrong test reference")
    if failure["baseline"] and ref["path"] == failure["baseline"]["path"] and "commit" in failure["baseline"]:
        name = _baseline_id(test, failure.get("targets"), failure["baseline"]["target"])
        require(name and name in failure_ids(text.encode()), "cited baseline must show this exact failed ID")
    else:
        require(_includes(text, test), "cited evidence does not identify this failure")


def validate(records, failure, entries):
    require(isinstance(entries, list) and entries, "expected nonempty entries")
    seen = set()
    for entry in entries:
        require(isinstance(entry, dict) and set(entry) == {"id", "class", "explanation", "next_action", "evidence"},
                "expected id, class, explanation, next_action and evidence")
        test = entry["id"]
        require(test in failure["failed"] and test not in seen, "duplicate or unknown failed ID")
        seen.add(test)
        require(entry["class"] in CLASSES and all(isinstance(entry[k], str) and entry[k].strip()
                for k in ("explanation", "next_action")), "invalid classification or missing explanation/action")
        require(isinstance(entry["evidence"], list) and entry["evidence"], "missing evidence")
        for ref in entry["evidence"]:
            _reference(records, failure, ref, test)
    require(seen == set(failure["failed"]), "assessment does not cover every failure")


def validated_answer(work, records, stem, failure, row):
    """Use one definition of receipt, evidence and identity for recording and later inspection."""
    from swfactory.evidence import accepted

    check_capture(work, stem, failure)
    receipt = read(path_for(work, stem, "dispatch"))
    proposal = path_for(work, stem, "proposal")
    answer = read(proposal)
    role = failure["role"]
    reviewer = reviewer_binding(row, role)
    session = receipt.get("session")
    require(row["digest"] == failure["assignment"] and failure["author"] == row["author"]
            and receipt.get("status") == "ready" and receipt.get("proposal") == digest(answer)
            and receipt.get("token") and receipt.get("token") == answer.get("token")
            and session and session != failure["implementer_session"]
            and answer.get("reviewer") == dict(role=role, vendor=reviewer["vendor"], session=session)
            and all(answer.get(k) == v for k, v in failure.items()), "invalid assessment receipt or reviewer")
    claim = read(path_for(work, digest(dict(session=session)), "reviewer-session"))
    require(claim == dict(assignment=row["digest"], token=answer["token"]), "stale assessment session")
    require(accepted(work, row, role, reviewer_id(failure), answer["token"], proposal, reviewer_session=session),
            "assessment lacks evidence")
    validate(records, failure, answer.get("entries"))
    return answer


def _complete(work, records, stem):
    failure = read(path_for(work, stem, "failure"))
    if failure.pop("digest", None) != digest(failure):
        return False
    for saved in (failure["result"], failure["baseline"], failure.get("inventory")):
        if saved and source(records, saved["path"])["sha256"] != saved["sha256"]:
            return False
    row = read_round(work, failure["artifact"], failure["round"])
    return read(path_for(work, stem, "assessment")) == validated_answer(work, records, stem, failure, row)


def _current_failures(work):
    """Include captured failures awaiting authorization. Only the newest attempt is actionable."""
    stems = {p.name.removesuffix("-failure.json") for p in (work / "reviews").glob("*-failure.json")}
    for path in (work / "checks").glob("*.json"):
        try:
            if read(capture_path(work, path.stem)).get("exit_code") == 0:
                continue
        except (OSError, Refused, ValueError):
            pass
        stems.add(path.stem)
    newest = {}
    for stem in stems:
        prefix, _, attempt = stem.rpartition("-")
        if attempt.isdecimal():
            newest[prefix] = max(newest.get(prefix, 0), int(attempt))
    return sorted(f"{prefix}-{attempt}" for prefix, attempt in newest.items())


def pending(work, records):
    items = []
    for stem in _current_failures(work):
        try:
            current = _complete(work, records, stem)
        except (Refused, ValueError, OSError, KeyError, TypeError):
            current = False
        if not current:
            items.append(stem)
    return items
