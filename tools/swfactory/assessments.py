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

from swfactory.assignments import artifact_dir, digest, read_round
from swfactory.sessions import Refused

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


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def _unique(pairs):
    require(len(pairs) == len(dict(pairs)), "duplicate JSON field")
    return dict(pairs)


def parse(data):
    try:
        obj = json.loads(data, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as err:
        raise Refused("invalid assessment JSON") from err
    require(isinstance(obj, dict), "expected a JSON object")
    return obj


def read(path):
    require(path.is_file(), f"missing {path.name}")
    return parse(path.read_bytes())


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


def path_for(work, stem, suffix):
    path = work.resolve() / "reviews" / f"{stem}-{suffix}.json"
    require(path.resolve() == path and path.parent == work.resolve() / "reviews", "invalid assessment output")
    return path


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
    return re.search(rf"(?<![\w.-]){re.escape(test)}(?![\w.-])", text) is not None


def note_failure(records, item, args, row, commits, role):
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
    text = raw.read_text(encoding="utf-8")
    require(all(_includes(text, test) for test in args.failed), "failed test or stage missing from result")
    baseline = None
    if args.baseline or args.base_commit:
        require(args.baseline and re.fullmatch("[0-9a-f]{40}|[0-9a-f]{64}", args.base_commit or ""),
                "a saved baseline needs its result and full base commit")
        base = evidence_file(records, args.baseline)
        require(base != raw and not base.name.lower().endswith(("-proposal.json", "-dispatch.json"))
                and args.base_commit not in commits.values()
                and _includes(base.read_text(encoding="utf-8"), args.base_commit), "wrong baseline commit")
        baseline = dict(source(records, args.baseline), commit=args.base_commit)
    elif (records / EXPECTED).exists():
        baseline = source(records, EXPECTED)
    failure = dict(role=role, item=item.id, task=args.task, kind=args.kind, attempt=args.attempt,
                   author=row["author"], implementer_session=args.implementer_session, assignment=row["digest"],
                   artifact=actual, round=row["round"], commits=commits, exit_code=args.exit_code, failed=args.failed,
                   result=source(records, args.result), baseline=baseline)
    path = path_for(item.path, stem, "failure")
    failure["digest"] = digest(failure)
    if row["round"] == 0:
        saved = artifact_dir(item.path, actual) / "implementation.json"
        if not saved.exists():
            write(saved, row)
        require(read_round(item.path, actual, 0) == row, "implementation assignment changed")
    write(path, failure)
    return path


def check_failure(records, item, args, commits):
    stem = key(item.track, args.task, args.kind, args.attempt)
    failure = read(path_for(item.path, stem, "failure"))
    require(failure.pop("digest", None) == digest(failure), "failure record changed")
    require((failure["item"], failure["task"], failure["kind"], failure["attempt"], failure["commits"])
            == (item.id, args.task, args.kind, args.attempt, commits), "stale failure or tested revisions")
    require(not path_for(item.path, stem, "assessment").exists(), "already assessed")
    newer = (item.path / "reviews").glob(f"{args.task}-{args.kind}-*-failure.json")
    require(not any(int(p.stem.rsplit("-", 2)[1]) > args.attempt for p in newer), "superseded failed attempt")
    for file in (failure["result"], failure["baseline"]):
        if file:
            require(source(records, file["path"])["sha256"] == file["sha256"], "result or baseline changed")
    return failure


def evidence_member(row, role, reviewer, output):
    """Bind an independent assessment to its own attempt without replacing a panel vote."""
    path = Path(output).resolve()
    stem = path.name.removesuffix("-proposal.json")
    work = path.parent.parent
    require(path.name.endswith("-proposal.json") and path == path_for(work, stem, "proposal")
            and work.name == row["item"], "wrong assessment destination")
    failure = read(path_for(work, stem, "failure"))
    require(failure.pop("digest", None) == digest(failure) and failure["assignment"] == row["digest"]
            and failure["role"] == role and failure["artifact"] == row["artifact"]
            and reviewer == "assessment-" + digest(failure)[:20], "wrong failure assignment")
    binding = row["policy"]["roles"][role]["resolved"]
    require(binding["vendor"] != row["author"] and binding["access"] == "read-only"
            and binding["run_as"] != "main", "assessment needs independent read-only reviewer")
    return dict(id=reviewer, provider=binding["vendor"], model=binding["model"], effort=binding["effort"])


def _reference(records, failure, ref, test):
    require(isinstance(ref, dict) and set(ref) in ({"path", "lines"}, {"path", "test_id"}),
            "cite a file and either a test ID or a line range")
    allowed = [f["path"] for f in (failure["result"], failure["baseline"]) if f]
    require(ref["path"] in allowed, "evidence must be this attempt or a matching baseline")
    text = evidence_file(records, ref["path"]).read_text(encoding="utf-8")
    if "lines" in ref:
        span = ref["lines"]
        lines = text.splitlines()
        require(isinstance(span, list) and len(span) == 2 and all(type(i) is int for i in span)
                and 1 <= span[0] <= span[1] <= len(lines), "invalid evidence range")
        text = "\n".join(lines[span[0] - 1:span[1]])
    else:
        require(ref["test_id"] == test, "wrong test reference")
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


def _complete(work, records, stem):
    """Recheck historical evidence against the round that requested it, even after new work."""
    from swfactory.evidence import accepted

    failure = read(path_for(work, stem, "failure"))
    if failure.pop("digest", None) != digest(failure):
        return False
    assessment = read(path_for(work, stem, "assessment"))
    receipt = read(path_for(work, stem, "dispatch"))
    proposal = path_for(work, stem, "proposal")
    if (receipt.get("status") != "ready" or receipt["proposal"] != digest(assessment)
            or read(proposal) != assessment or receipt["token"] != assessment["token"]
            or receipt["session"] != assessment["reviewer"]["session"]
            or any(assessment.get(k) != v for k, v in failure.items())):
        return False
    for saved in (failure["result"], failure["baseline"]):
        if saved and source(records, saved["path"])["sha256"] != saved["sha256"]:
            return False
    validate(records, failure, assessment["entries"])
    row = read_round(work, failure["artifact"], failure["round"])
    reviewer = "assessment-" + digest(failure)[:20]
    return row["digest"] == failure["assignment"] and accepted(
        work, row, failure["role"], reviewer, receipt["token"], proposal)


def pending(work, records):
    items = []
    for path in sorted((work / "reviews").glob("*-failure.json")):
        stem = path.name.removesuffix("-failure.json")
        try:
            current = _complete(work, records, stem)
        except (Refused, ValueError, OSError, KeyError, TypeError):
            current = False
        if not current:
            items.append(stem)
    return items
