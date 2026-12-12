"""Opt-in failure assessments. Run a fresh read-only command, then separately record its exact answer."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path

from swfactory import assessments as a, evidence, session_cli
from swfactory.adapters import plan_command, run_invocation
from swfactory.assignments import active_assignment, digest, implementation
from swfactory.config import PROJECT_CONFIG, factory_home, load_project_config
from swfactory.gitutil import run_git
from swfactory.locate import find_project
from swfactory.roles import ResolvedRole
from swfactory.session_cli import check_unowned, checked_session
from swfactory.targets import target_heads, target_folder
from swfactory.verdict import without_stamp
from swfactory.workitems import find_work_item


def add_commands(commands):
    group = commands.add_parser("assessment", help="assess a failed check without changing its result")
    actions = group.add_subparsers(dest="action", required=True)
    for action in ("capture", "request", "run", "record", "pending"):
        cmd = actions.add_parser(action)
        cmd.add_argument("id")
        cmd.add_argument("--project", type=Path)
        if action != "pending":
            cmd.add_argument("--task", required=True)
            cmd.add_argument("--kind", choices=("quick", "acceptance", "full"), required=True)
            cmd.add_argument("--attempt", type=int, required=True)
        if action in ("capture", "request"):
            cmd.add_argument("--result", required=True, help="records-relative check log")
        if action == "capture":
            cmd.add_argument("--check", required=True, nargs=argparse.REMAINDER, help="executable and arguments")
        if action == "request":
            cmd.add_argument("--exit-code", type=int, required=True)
            cmd.add_argument("--failed", action="append", required=True, help="one per failed test or stage")
            cmd.add_argument("--implementer-session", required=True)
            cmd.add_argument("--assignment-task", help="task with saved implementer, required at the gate")
            cmd.add_argument("--author", choices=("openai", "claude"), help="implementer before round one")
            cmd.add_argument("--decision", help="owner attribution decision for ambiguous earlier work")
            cmd.add_argument("--baseline", help="records-relative baseline log, if outside expected failures")
            cmd.add_argument("--base-commit")
            cmd.add_argument("--baseline-target", help="target key when the tested map has several targets")
        if action == "record":
            cmd.add_argument("--input", type=Path, required=True)
        cmd.set_defaults(handler=command)


def tested_commits(paths, item):
    commits = target_heads(paths, item)
    if not commits and paths.layout == "in-repo":
        commits = {".": run_git(paths.root, "rev-parse", "HEAD")}
    a.require(commits, "missing target commits")
    return commits


def tested_changes(paths, commits):
    """Record uncommitted product content separately from its base commits."""
    changes = {}
    for name in commits:
        root = target_folder(paths, name)
        scope = ["--", "."]
        if root.resolve() == paths.records.resolve():
            scope.extend([":(exclude)sw-factory", ":(exclude)sw-factory.yaml"])
        elif paths.records.resolve().is_relative_to(root.resolve()):
            scope.append(":(exclude)" + paths.records.resolve().relative_to(root.resolve()).as_posix())
        diff = run_git(root, "diff", "--no-ext-diff", "--binary", "HEAD", *scope)
        status = run_git(root, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no", *scope)
        files = run_git(root, "ls-files", "-o", "-z", "--exclude-standard", *scope)
        extra = {}
        for rel in filter(None, files.split("\0")):
            path = root / rel
            if path.is_symlink():
                extra[rel] = os.readlink(path)
            elif path.is_file():
                extra[rel] = hashlib.sha256(path.read_bytes()).hexdigest()
        changes[name] = digest(dict(diff=diff, status=status, untracked=extra)) if diff or status or extra else "clean"
    return changes


def _capture(paths, item, args, actor, session, stem):
    """Bind a single check's actual command outcome to the code that ran."""
    records = paths.records
    target = records / args.result
    receipt = a.capture_path(item.path, stem)
    a.require(args.check and args.check[0] and not Path(args.result).is_absolute()
              and ":" not in args.result and "\\" not in args.result and ".." not in Path(args.result).parts
              and target.resolve().parent == (item.path.resolve() / "reviews")
              and target.resolve() == target and target.suffix in (".log", ".txt"),
              "supply --check and a new records-relative .log or .txt under the item's reviews")

    def resolve(_):
        cfg = load_project_config(records / PROJECT_CONFIG)
        settings = cfg.orchestration or {}
        a.require(settings.get("failure_review") and bool(settings.get("ownership")) == bool(session),
                  "assessment configuration changed")
        if not session:
            a.require(_local_actor(cfg, args) == actor, "lead changed during check")
        commits = tested_commits(paths, item)
        return dict(output=str(target), commits=commits, changes=tested_changes(paths, commits),
                    verification=settings["verification"], role=settings["failure_review"], actor=actor)

    before = resolve(stem)
    a.require(not receipt.exists() and not target.exists(), "this check already has a capture or result")
    with (session.job("capture:" + stem, resolve) if session else nullcontext()) as job:
        with tempfile.TemporaryDirectory(prefix="sw-factory-check-") as folder:
            inventory = Path(folder) / "failed.json"
            env = dict(os.environ, SW_FACTORY_FAILURES_FILE=str(inventory))
            try:
                result = subprocess.run(args.check, cwd=paths.root, env=env, stdin=subprocess.DEVNULL,
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, check=False)
            except FileNotFoundError as err:
                raise a.Refused(f"cannot launch {args.check[0]!r}: executable not found. "
                                "For shell syntax supply the shell and its arguments after --check.") from err
            supplied = bool(result.returncode and inventory.is_file())
            if supplied:
                try:
                    failed = json.loads(inventory.read_text(encoding="utf-8-sig"))
                    a.validate_inventory(failed)
                    a.require(failed, "empty failure inventory")
                except (OSError, ValueError, a.Refused) as err:
                    raise a.Refused("SW_FACTORY_FAILURES_FILE requires a nonempty JSON array "
                                    "of unique failed test or stage IDs") from err
            else:
                failed = (a.failure_ids(result.stdout) or [args.kind]) if result.returncode else []
        with job.publish() if job else nullcontext():
            a.require(resolve(stem) == before and not receipt.exists(), "tested state changed during check")
            session_cli.record_lead(paths, item, args, session, "assessment_capture_finish")
            target.parent.mkdir(parents=True, exist_ok=True)
            with target.open("xb") as stream:
                stream.write(result.stdout)
            saved = a.save_capture(records, item, stem, args.result, result.returncode, failed,
                                   before["commits"], before["changes"], runner_inventory=supplied)
            return dict(saved, capture=str(receipt))


def _assignment(work, task):
    row = active_assignment(work, task)
    a.require(row, "freeze the implementing task before requesting assessment")
    return row


def _request(paths, item, cfg, args):
    task = args.assignment_task or args.task
    commits = tested_commits(paths, item)
    row = active_assignment(item.path, task)
    if row:
        a.require(not args.author or args.author == row["author"], "author conflicts with the saved implementer")
        a.require(not args.decision, "the original author is already recorded")
    else:
        a.require(args.kind == "quick" and task == args.task, "need the saved implementing task")
        # A new failed log is not evidence of earlier unattributed work.
        log = a.evidence_file(paths.records, args.result)
        if log.name != f"{task}-quick-{args.attempt}.log":
            log = None
        try:
            row = implementation(item.path, cfg, task, commits, args.author, args.decision, log)
        except ValueError as err:
            raise a.Refused(str(err)) from err
    a.require(row["policy"]["verification"] == cfg.orchestration["verification"], "verification policy changed")
    path = a.note_failure(paths.records, item, args, row, commits, tested_changes(paths, commits),
                          cfg.orchestration["failure_review"])
    return dict(failure=str(path), pending=True)


def _local_actor(cfg, args):
    check_unowned(cfg, args)
    return dict(session=os.getenv("SW_FACTORY_SESSION") or "local", run=os.getenv("SW_FACTORY_RUN"),
                app=os.getenv("SW_FACTORY_HOST"))


def _snapshot(paths, item, args, actor, stem):
    records = paths.records
    cfg = load_project_config(records / PROJECT_CONFIG)
    settings = cfg.orchestration or {}
    commits = tested_commits(paths, item)
    failure = a.check_failure(records, item, args, commits, tested_changes(paths, commits))
    row = _assignment(item.path, failure["artifact"])
    policy = row["policy"]
    role = settings.get("failure_review")
    a.require(role == failure["role"] and row["digest"] == failure["assignment"]
              and row["author"] == failure["author"] and settings.get("verification") == policy["verification"],
              "assessment assignment or policy changed")
    binding = a.reviewer_binding(row, role)
    a.require(settings["ownership"] == bool(actor.get("host")), "ownership policy changed")
    if not settings["ownership"]:
        a.require(_local_actor(cfg, args) == actor, "lead changed during assessment")
    output = a.path_for(item.path, stem, "proposal")
    return dict(failure=failure, actor=actor, binding=binding, grant=None, output=str(output),
                verification=policy["verification"], assignment=row["digest"])


def _evidence_row(work, snap):
    # Isolated from a code vote even when the same role is used for both.
    failure = snap["failure"]
    row = _assignment(work, failure["artifact"])
    role = snap["binding"]["role"]
    reviewer = a.reviewer_id(failure)
    a.require(all(entry["id"] != reviewer for entry in row["roster"].get(role, [])),
              "assessment ID conflicts with a panel reviewer")
    return row, role, reviewer


def _prompt(records, failure):
    text = (factory_home() / "prompts/failure-assessment.md").read_text(encoding="utf-8")
    data = {k: failure[k] for k in ("task", "kind", "attempt", "commits", "changes", "failed", "exit_code")}
    if failure.get("inventory"):
        data["inventory"] = dict(failure["inventory"], failed=failure["failed"], targets=failure.get("targets"))
    for name in ("result", "baseline"):
        source = failure[name]
        if source:
            raw = a.decode(a.evidence_file(records, source["path"]).read_bytes())
            if name == "baseline":
                raw = {n: line for n, line in enumerate(raw.splitlines(), 1)
                       if any((test.partition("::")[2] if failure.get("targets") else test) in line
                              for test in failure["failed"])}
            data[name] = dict(source, text=raw)
    return text + "\n" + json.dumps(data, ensure_ascii=False)


def _proposal(work, records, snap, result, output, token):
    a.require(result.ok and result.observation, "independent command failed")
    session = result.observation.session
    failure = snap["failure"]
    a.require(session and session not in (failure["implementer_session"], snap["actor"]["session"]),
              "missing or conflicting reviewer session")
    # Keep a session claim even if this attempt returned a malformed answer.
    claim = a.path_for(work, digest(dict(session=session)), "reviewer-session")
    a.write(claim, dict(assignment=snap["assignment"], token=token))
    data = a.parse(without_stamp(output.read_text(encoding="utf-8")))
    a.require(set(data) == {"entries"}, "expected entries only")
    a.validate(records, failure, data["entries"])
    role = snap["binding"]
    return dict(failure, entries=data["entries"], context=digest(snap), token=token,
                reviewer=dict(role=role["role"], vendor=role["vendor"], session=session))


def _run(paths, item, args, session, actor, stem):
    work = item.path

    def resolve(_):
        return _snapshot(paths, item, args, actor, stem)

    def lead_sample():
        return session.last_lead if session else getattr(args, "lead_evidence", None)

    snap = resolve(stem)
    output = Path(snap["output"])
    receipt = a.path_for(work, stem, "dispatch")
    row, role, reviewer = _evidence_row(work, snap)
    token = uuid.uuid4().hex
    ctx = evidence.context(row, role, reviewer, token, output, session=actor["session"], run=actor["run"])
    enabled = snap["verification"] != "off"
    with (session.job("assessment:" + stem, resolve) if session else nullcontext()) as job:
        with tempfile.TemporaryDirectory(prefix="sw-factory-assess-") as folder:
            staged = Path(folder) / "answer.md"
            binding = ResolvedRole(**snap["binding"])
            inv = plan_command(binding, staged)
            a.require(inv.kind == "command" and inv.sandbox == "read-only", "need a read-only command")
            prompt = _prompt(paths.records, snap["failure"])
            with job.publish() if job else nullcontext():
                a.require(snap == resolve(stem), "assessment changed before dispatch")
                a.write(receipt, dict(token=token, status="pending"), replace=True)
                if enabled:
                    evidence.start(work, ctx, lead=lead_sample())
            closed = False
            result = None
            try:
                result = run_invocation(inv, binding, prompt, staged, capture_evidence=True)
                with job.publish() if job else nullcontext():
                    a.require(snap == resolve(stem) and a.read(receipt).get("token") == token, "stale assessment")
                    session_cli.record_lead(paths, item, args, session, "assessment_run_finish")
                    proposal = _proposal(work, paths.records, snap, result, staged, token)
                    if enabled:
                        outcome = evidence.finish(work, ctx, lead=lead_sample(), observation=result.observation, output=a.encode(proposal))
                        closed = True
                        a.require(outcome["allowed"], "insufficient or conflicting assessment evidence")
                    a.write(output, proposal, replace=True)
                    a.write(receipt, dict(token=token, status="ready", session=result.observation.session,
                                          proposal=digest(proposal)), replace=True)
            finally:
                if enabled and not closed:
                    # An invalidated job cannot close its own attempt after another lead takes over.
                    with job.publish() if job else nullcontext():
                        a.require(snap == resolve(stem) and a.read(receipt).get("token") == token,
                                  "stale assessment")
                        evidence.finish(work, ctx, lead=lead_sample(),
                                        observation=result.observation if result else None, success=False)
    return dict(input=str(output))


def _record(paths, item, args, actor, stem):
    snap = _snapshot(paths, item, args, actor, stem)
    work = item.path
    path = Path(snap["output"])
    a.require(args.input.resolve() == path, "wrong assessment output")
    row = _assignment(work, snap["failure"]["artifact"])
    proposal = a.validated_answer(work, paths.records, stem, snap["failure"], row)
    a.require(proposal.get("context") == digest(snap), "stale assessment")
    final = a.path_for(work, stem, "assessment")
    a.write(final, proposal)
    return dict(assessment=str(final))


def _command(args):
    start = args.project or Path.cwd()
    paths = find_project(start.parent if start.is_file() else start)
    item = find_work_item(paths.records, args.id)
    cfg = load_project_config(paths.records / PROJECT_CONFIG)
    settings = cfg.orchestration or {}
    if args.action == "pending":
        return dict(pending=a.pending(item.path, paths.records))
    a.require(settings.get("failure_review"), "failure_review is not configured")
    stem = a.key(item.track, args.task, args.kind, args.attempt)
    session = checked_session(paths, item) if settings.get("ownership") else None
    with session.mutation() if session else nullcontext(_local_actor(cfg, args)) as actor:
        a.require(settings["verification"] != "required", "lead verification is unavailable")
        session_cli.record_lead(paths, item, args, session, "assessment_" + args.action)
        # A refreshed observation is checked separately from the stable authority.
        actor = {k: actor[k] for k in ("session", "run", "host", "app") if k in actor}
        if args.action == "request":
            return _request(paths, item, cfg, args)
        if args.action == "record":
            return _record(paths, item, args, actor, stem)
    if args.action == "capture":
        return _capture(paths, item, args, actor, session, stem)
    return _run(paths, item, args, session, actor, stem)


def command(args):
    result = _command(args)
    print(json.dumps(result))
    return result["exit_code"] if args.action == "capture" else 0
