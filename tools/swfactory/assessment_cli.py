"""Opt-in failure assessments. Run a fresh read-only command, then separately record its exact answer."""
from __future__ import annotations

import json
import os
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path

from swfactory import assessments as a, evidence
from swfactory.adapters import plan_invocation, run_invocation
from swfactory.assignments import active_assignment, digest, implementation, team
from swfactory.config import PROJECT_CONFIG, factory_home, load_project_config
from swfactory.gitutil import run_git
from swfactory.locate import find_project
from swfactory.roles import ResolvedRole
from swfactory.session_cli import check_unowned, checked_session
from swfactory.targets import target_heads
from swfactory.verdict import _without_stamp
from swfactory.workitems import find_work_item


def add_commands(commands):
    group = commands.add_parser("assessment", help="assess a failed check without changing its result")
    actions = group.add_subparsers(dest="action", required=True)
    for action in ("request", "run", "record", "pending"):
        cmd = actions.add_parser(action)
        cmd.add_argument("id")
        cmd.add_argument("--project", type=Path)
        if action != "pending":
            cmd.add_argument("--task", required=True)
            cmd.add_argument("--kind", choices=("quick", "acceptance", "full"), required=True)
            cmd.add_argument("--attempt", type=int, required=True)
        if action == "request":
            cmd.add_argument("--result", required=True, help="records-relative failed log")
            cmd.add_argument("--exit-code", type=int, required=True)
            cmd.add_argument("--failed", action="append", required=True, help="one per failed test or stage")
            cmd.add_argument("--implementer-session", required=True)
            cmd.add_argument("--assignment-task", help="task with saved implementer, required at the gate")
            cmd.add_argument("--author", choices=("openai", "claude"), help="implementer before round one")
            cmd.add_argument("--decision", help="owner attribution decision for ambiguous earlier work")
            cmd.add_argument("--baseline", help="records-relative baseline log, if outside expected failures")
            cmd.add_argument("--base-commit")
        if action == "record":
            cmd.add_argument("--input", type=Path, required=True)
        cmd.set_defaults(handler=command)


def tested_commits(paths, item):
    commits = target_heads(paths, item)
    if not commits and paths.layout == "in-repo":
        commits = {".": run_git(paths.root, "rev-parse", "HEAD")}
    a.require(commits, "missing target commits")
    return commits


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
    path = a.note_failure(paths.records, item, args, row, commits, cfg.orchestration["failure_review"])
    return dict(failure=str(path), pending=True)


def _local_actor(cfg, args):
    check_unowned(cfg, args)
    return dict(session=os.getenv("SW_FACTORY_SESSION") or "local", run=os.getenv("SW_FACTORY_RUN"),
                app=os.getenv("SW_FACTORY_HOST"))


def _snapshot(paths, item, args, actor, stem):
    records = paths.records
    cfg = load_project_config(records / PROJECT_CONFIG)
    settings = cfg.orchestration or {}
    failure = a.check_failure(records, item, args, tested_commits(paths, item))
    row = _assignment(item.path, failure["artifact"])
    policy = row["policy"]
    role = settings.get("failure_review")
    a.require(role == failure["role"] and role in policy["roles"] and row["digest"] == failure["assignment"] and
              team(cfg, policy["origin"], row["author"]) == policy, "assessment assignment or policy changed")
    binding = policy["roles"][role]["resolved"]
    a.require(binding["vendor"] != failure["author"] and binding["access"] == "read-only"
              and binding["run_as"] != "main", "assessment needs an independent read-only reviewer")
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
    reviewer = "assessment-" + digest(failure)[:20]
    a.require(all(entry["id"] != reviewer for entry in row["roster"].get(role, [])),
              "assessment ID conflicts with a panel reviewer")
    return row, role, reviewer


def _prompt(records, failure):
    text = (factory_home() / "prompts/failure-assessment.md").read_text(encoding="utf-8")
    data = {k: failure[k] for k in ("task", "kind", "attempt", "commits", "failed", "exit_code")}
    for name in ("result", "baseline"):
        source = failure[name]
        if source:
            raw = a.evidence_file(records, source["path"]).read_text(encoding="utf-8")
            if name == "baseline":
                raw = {n: line for n, line in enumerate(raw.splitlines(), 1)
                       if any(test in line for test in failure["failed"])}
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
    data = a.parse(_without_stamp(output.read_text(encoding="utf-8")))
    a.require(set(data) == {"entries"}, "expected entries only")
    a.validate(records, failure, data["entries"])
    role = snap["binding"]
    return dict(failure, entries=data["entries"], context=digest(snap), token=token,
                reviewer=dict(role=role["role"], vendor=role["vendor"], session=session))


def _run(paths, item, args, session, actor, stem):
    work = item.path

    def resolve(_):
        return _snapshot(paths, item, args, actor, stem)

    snap = resolve(stem)
    output = Path(snap["output"])
    receipt = a.path_for(work, stem, "dispatch")
    row, role, reviewer = _evidence_row(work, snap)
    token = uuid.uuid4().hex
    ctx = evidence.context(row, role, reviewer, token, output, session=actor["session"], run=actor["run"])
    enabled = snap["verification"] != "off"
    with (session.job("assessment:" + stem, resolve) if session else nullcontext()) as job:
        with job.publish() if job else nullcontext():
            a.require(snap == resolve(stem), "assessment changed before dispatch")
            if enabled:
                evidence.start(work, ctx)
            a.write(receipt, dict(token=token, status="pending"), replace=True)
        with tempfile.TemporaryDirectory(prefix="sw-factory-assess-") as folder:
            staged = Path(folder) / "answer.md"
            binding = ResolvedRole(**snap["binding"])
            # Select the existing headless command route for both vendors, including a Claude lead.
            inv = plan_invocation(binding, "openai", staged)
            a.require(inv.kind == "command" and inv.sandbox == "read-only", "need a read-only command")
            result = run_invocation(inv, binding, _prompt(paths.records, snap["failure"]), staged,
                                    capture_evidence=True)
            with job.publish() if job else nullcontext():
                a.require(snap == resolve(stem) and a.read(receipt).get("token") == token, "stale assessment")
                proposal = None
                try:
                    proposal = _proposal(work, paths.records, snap, result, staged, token)
                finally:
                    if enabled:
                        outcome = evidence.finish(work, ctx, observation=result.observation,
                                                  output=a.encode(proposal) if proposal else None,
                                                  success=proposal is not None)
                a.require(not enabled or outcome["allowed"], "insufficient or conflicting assessment evidence")
                a.write(output, proposal, replace=True)
                a.write(receipt, dict(token=token, status="ready", session=result.observation.session,
                                      proposal=digest(proposal)), replace=True)
    return dict(input=str(output))


def _record(paths, item, args, actor, stem):
    snap = _snapshot(paths, item, args, actor, stem)
    work = item.path
    path = Path(snap["output"])
    a.require(args.input.resolve() == path, "wrong assessment output")
    proposal = a.read(path)
    receipt = a.read(a.path_for(work, stem, "dispatch"))
    a.require(receipt.get("status") == "ready" and receipt.get("proposal") == digest(proposal)
              and receipt["token"] == proposal["token"] and proposal["context"] == digest(snap)
              and all(proposal.get(k) == v for k, v in snap["failure"].items()), "stale or invalid assessment")
    row, role, reviewer = _evidence_row(work, snap)
    a.require(evidence.accepted(work, row, role, reviewer, proposal["token"], path), "assessment lacks evidence")
    a.validate(paths.records, snap["failure"], proposal["entries"])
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
        if args.action == "request":
            return _request(paths, item, cfg, args)
        if args.action == "record":
            return _record(paths, item, args, actor, stem)
    return _run(paths, item, args, session, actor, stem)


def command(args):
    print(json.dumps(_command(args)))
    return 0
