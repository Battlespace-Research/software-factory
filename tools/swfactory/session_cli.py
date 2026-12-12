"""Command-line session actions and shared checks for enabled projects."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import nullcontext
import re
import tempfile
from pathlib import Path

from swfactory.assignments import code_identity, latest, current_policy, same_revision
from swfactory import roster, evidence
from swfactory.mergegate import GATE_FILE
from swfactory.roles import ResolvedRole
from swfactory.config import PROJECT_CONFIG, factory_home, load_project_config
from swfactory.gitutil import GitError, current_branch, ref_exists, run_git
from swfactory.locate import find_project
from swfactory.sessions import HOSTS, Refused, Session
from swfactory.targets import target_folder, target_heads
from swfactory.workitems import find_work_item


def add_commands(commands):
    session = commands.add_parser("session", help="manage the lead of an item")
    actions = session.add_subparsers(dest="action", required=True)
    for name in ("status", "acquire", "check", "release", "recover", "register", "unregister", "begin", "end"):
        action = actions.add_parser(name)
        action.add_argument("id")
        action.add_argument("--project", type=Path)
        if name == "acquire":
            action.add_argument("--accept-handoff", metavar="PRIOR_RUN")
            action.add_argument("--note")
            action.add_argument("--host", choices=HOSTS, required=True)
            action.add_argument("--session", required=True)
        if name in ("recover", "release"):
            action.add_argument("--note", required=True)
        if name == "recover":
            action.add_argument("--expected-run", required=True)
            action.add_argument("--owner-confirmed", action="store_true")
            action.add_argument("--drained", action="store_true")
        if name in ("register", "unregister"):
            action.add_argument("--worker", required=True)
        if name in ("register", "begin", "end"):
            action.add_argument("--assignment", required=True)
        action.set_defaults(handler=command)


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _snapshot(paths, item):
    progress = item.path / "progress.md"
    first = progress.read_text(encoding="utf-8-sig").splitlines() if progress.exists() else []
    targets = target_heads(paths, item)
    target_state = {}
    for name in targets:
        repo = target_folder(paths, name)
        target_state[name] = dict(branch=current_branch(repo),
                                  changes=run_git(repo, "--no-optional-locks", "status", "--short"))
    return dict(branch=current_branch(paths.records),
                records=run_git(paths.records, "rev-parse", "HEAD") if ref_exists(paths.records, "HEAD") else None,
                targets=targets, target_state=target_state,
                approvals={p.name: _sha(p) for p in sorted((item.path / "approvals").glob("*.md"))},
                changes=run_git(item.path, "--no-optional-locks", "status", "--short", "--", "."),
                pending=next(iter(first), ""))


def command(args):
    project = args.project or Path.cwd()
    paths = find_project(project.parent if project.is_file() else project)
    cfg = load_project_config(paths.records / PROJECT_CONFIG)
    if not (cfg.orchestration or {}).get("ownership"):
        raise ValueError("enable orchestration.ownership for session commands")
    item = find_work_item(paths.records, args.id)
    if args.action in ("status", "recover", "release", "end", "unregister"):
        session = Session(paths.records, item.id)
    else:
        session = checked_session(paths, item)

    def snapshot():
        try:
            return _snapshot(paths, item)
        except (ValueError, GitError, OSError) as exc:
            if args.action != "recover":
                raise
            return {"error": str(exc)}

    def resolve(key):
        return assignment(paths, item, key)

    if args.action == "register":
        result = session.register(args.worker, args.assignment, resolve)
    elif args.action == "unregister":
        result = session.unregister(args.worker)
    elif args.action == "begin":
        result = session.begin(args.assignment, resolve)
    elif args.action == "end":
        result = session.end(args.assignment)
    elif args.action == "status":
        result = session.status()
    elif args.action == "acquire":
        if cfg.orchestration["verification"] == "required":
            raise Refused("cannot verify this lead directly")
        result = session.acquire(args.host, args.session, snapshot, accept=args.accept_handoff, note=args.note)
    elif args.action == "check":
        result = session.check()
    elif args.action == "release":
        result = session.release(args.note, snapshot)
    elif args.action == "recover":
        result = session.recover(args.expected_run, args.owner_confirmed, args.drained, args.note, snapshot)
    else:
        raise ValueError("unknown session action")
    print(json.dumps(result, indent=2))
    return 0


def _destination(work, name):
    path = work / "reviews" / name
    if path.resolve() != work.resolve() / "reviews" / name or ":" in name:
        raise Refused("review destination must stay inside the item")
    return path.resolve()


def assignment(paths, item, key):
    """Re-read the exact assignment and the inputs that make an in-flight result current."""
    match = re.fullmatch(r"([^:]+):r([1-9][0-9]*):([a-z][a-z0-9-]*):([a-z][a-z0-9-]{0,31})", key)
    if not match:
        raise ValueError("expected artifact:rN:role:reviewer")
    artifact, number, role, reviewer = match.groups()
    work = item.path
    row = latest(work, artifact)
    if not row or row["round"] != int(number):
        raise Refused("no current assignment for this round")
    try:
        current_policy(load_project_config(paths.records / PROJECT_CONFIG), row)
    except ValueError as exc:
        raise Refused(str(exc)) from exc
    due, _ = roster.due(work, row)
    choices = [m for m in due.get(role, []) if m["id"] == reviewer]
    if len(choices) != 1:
        raise Refused("no unique assignment for this reviewer and round")
    if artifact in ("spec", "plan"):
        if not role.startswith("doc-reviewer-"):
            raise Refused("expected a document reviewer")
        from swfactory.document_panel import document_identity
        revision = document_identity(work, artifact, str(row["revision"]))
    else:
        if not role.startswith("lens-"):
            raise Refused("expected a code lens")
        revision = code_identity(paths, item, bare="@" not in row["identity"])
    if not same_revision(revision, row["identity"]):
        raise Refused("artifact has changed since this assignment was frozen")
    path = roster.report_path(work, row, role, reviewer)
    output = _destination(work, path.name)
    binding = dict(output=str(output), role=role, reviewer=choices[0], frozen=row, revision=revision)
    # Report mode checks the active token and sequential record separately at
    # finish. The invocation itself adds its start record after registration.
    if row["policy"]["verification"] == "off":
        attempts = work / "assignments" / artifact / f"r{number}" / f"{role}--{reviewer}"
        binding["attempt"] = {p.name: _sha(p) for p in attempts.glob("attempt-*.json")}
    return binding


def _resolved(binding, args):
    row, member = binding["frozen"], binding["reviewer"]
    if args.revision is not None and (row["revision"] is None or args.revision != str(row["revision"])):
        raise Refused("revision differs from the frozen assignment")
    if args.author and args.author != row["author"]:
        raise Refused("author conflicts with the frozen assignment")
    primary = row["policy"]["roles"][args.role]
    if args.reviewer == "primary":
        return ResolvedRole(**primary["fallback" if args.fallback else "resolved"])
    if args.fallback or member["provider"] not in ("openai", "claude", "gemini"):
        raise Refused("no matching command adapter or fallback for this peer")
    return ResolvedRole(args.role, member["provider"], member["model"], member["effort"],
                        "headless", "read-only", False)


def validate_request(args, work, row, due):
    """A malformed request must not save an assignment, invalidate a prior vote or launch a provider."""
    members = [member for member in due.get(args.role, []) if member["id"] == args.reviewer]
    if len(members) != 1:
        raise Refused("no unique assignment for this reviewer and round")
    role = _resolved({"frozen": row, "reviewer": members[0]}, args)
    if role.vendor == "gemini":
        from swfactory.adapters import plan_invocation
        paths = find_project(work)
        prompt = args.prompt.resolve()
        if prompt.is_relative_to(paths.records) or prompt.is_relative_to(paths.root):
            raise Refused("the optional peer requires an external self-contained brief")
        plan_invocation(role, args.host, args.out, args.schema)
    name = roster.report_path(work, row, args.role, args.reviewer).name
    if args.out.resolve() != _destination(work, name):
        raise Refused("output differs from the assignment")
    prompt = args.prompt.resolve()
    if prompt.is_relative_to((work / "reviews").resolve()):
        raise Refused("use an independent review brief")
    if not prompt.is_file():
        raise ValueError(f"cannot read the prompt file {prompt}")


def role_run(args, paths, item, session, handler):
    if not args.artifact or not args.round:
        raise ValueError("supply --item, --artifact and --round for this assignment")
    args.project = paths.records
    if not re.fullmatch("[a-z][a-z0-9-]{0,31}", args.reviewer):
        raise ValueError("expected --reviewer to be a lowercase reviewer ID")
    key = f"{args.artifact}:r{args.round}:{args.role}:{args.reviewer}"
    output = args.out.resolve()

    def resolve(key):
        binding = assignment(paths, item, key)
        args.saved_role = _resolved(binding, args)
        return binding

    def check():
        binding = resolve(key)
        if binding["output"] != str(output):
            raise Refused("output differs from the assignment")
        return binding["frozen"]

    with session.job(key, resolve, worker_ok=True, output=output) if session else nullcontext() as job:
        with job.publish() if job else nullcontext() as actor:
            row = check()
            validate_request(args, item.path, row, roster.due(item.path, row)[0])
            args.capture_evidence = row["policy"]["verification"] == "report"

            def reserve(token):
                ctx = command_context(row, args, output, token, actor)
                evidence.start(item.path, ctx)

            token = roster.begin_attempt(item.path, row, args.role, args.reviewer,
                                         reserve=reserve if args.capture_evidence else None)
        with tempfile.TemporaryDirectory(prefix="sw-factory-") as stage:
            args.out = Path(stage) / output.name
            code = handler(args)
            with job.publish() if job else nullcontext() as actor:
                if not job:
                    check_unowned(load_project_config(paths.records / PROJECT_CONFIG), args)
                if check() != row:
                    raise Refused("superseded assignment")
                output_bytes = None if code else args.out.read_bytes()
                if args.capture_evidence:
                    ctx = command_context(row, args, output, token, actor)
                    saved = evidence.finish(item.path, ctx, observation=getattr(args, "observation", None),
                                             output=output_bytes, success=code == 0)
                    if not code and not saved["allowed"]:
                        raise Refused("worker evidence does not match the frozen assignment")
                if code:
                    return code
                roster.finish_attempt(item.path, row, args.role, args.reviewer, token, output_bytes)
    if args.capture_evidence:
        print(f"Execution evidence {saved['status']} ({saved['source']})")
    print(f"wrote {output}")
    return 0


def gate(args, paths, item, session, handler):
    def resolve(key):
        return dict(output=str(item.path / GATE_FILE), snapshot=_snapshot(paths, item),
                    assignments={str(p): _sha(p) for p in (item.path / "assignments").rglob("*.json")},
                    reviews={str(p): _sha(p) for p in (item.path / "reviews").glob("*") if p.is_file()})

    with session.job("gate", resolve) as job:
        args.gate_job = job
        return handler(args)


def observer_output(args):
    output = args.out.resolve()
    for candidate in (output.parent, Path.cwd(), args.from_review_md):
        # The bundled REVIEW.md is a template. Its neighboring YAML still has placeholders.
        if candidate is None or candidate.resolve() == (factory_home() / "templates/project/REVIEW.md").resolve():
            continue
        try:
            paths = find_project(candidate)
        except FileNotFoundError:
            continue
        if not (output.is_relative_to(paths.records) or output.is_relative_to(paths.root)
                or (output.exists() and output.stat().st_nlink > 1)):
            continue
        from swfactory.config import _read_yaml
        raw = _read_yaml(paths.records / PROJECT_CONFIG)
        if not isinstance(raw, dict) or "orchestration" not in raw:
            continue
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        if cfg.orchestration is not None:
            raise Refused("render observer prompts to an external staging folder")


def checked_session(paths, item):
    def check(host, session):
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        if not (cfg.orchestration or {}).get("ownership"):
            raise Refused("ownership changed during the operation")
        try:
            return evidence.check_lead(cfg, host, session)
        except ValueError as err:
            raise Refused(str(err)) from err

    return Session(paths.records, item.id, check_lead=check)


def check_unowned(cfg, args):
    if (cfg.orchestration or {}).get("verification", "off") == "off":
        return
    host = os.getenv("SW_FACTORY_HOST") or getattr(args, "host", "")
    session = os.getenv("SW_FACTORY_SESSION")
    if host not in ("codex", "claude", "openai") or not session:
        raise Refused("lead evidence requires SW_FACTORY_HOST (codex, openai or claude) and SW_FACTORY_SESSION")
    try:
        return evidence.check_lead(cfg, host, session)
    except ValueError as err:
        raise Refused(str(err)) from err


def command_context(row, args, output, token, actor):
    actor = actor or {"session": os.getenv("SW_FACTORY_SESSION")}
    return evidence.context(row, args.role, args.reviewer, token, output,
                            session=actor["session"], run=actor.get("run"),
                            grant=actor if "assignment" in actor else None, fallback=args.fallback)


def native_evidence(args, paths=None, item=None, lead=None):
    if not item:
        raise ValueError("evidence requires an opted-in project")
    binding = assignment(paths, item, args.assignment)
    row = binding["frozen"]
    if row["policy"]["verification"] != "report":
        raise Refused("host evidence requires report mode")
    work, output = item.path, Path(binding["output"])
    role, name = binding["role"], binding["reviewer"]["id"]
    meta = json.loads(args.metadata.read_text(encoding="utf-8-sig")) if args.metadata else None
    evidence.host_observation(args.session, meta)
    run = (lead or {}).get("run")
    current = roster.open_token(work, row, role, name)

    def context(token):
        return evidence.context(row, role, name, token, output, session=args.session, run=run)

    if args.phase == "start":
        if args.failed:
            raise ValueError("--failed requires --phase finish")
        if current and evidence.is_open(work, row, role, name, run):
            raise Refused("a host attempt is already open")

        def reserve(token):
            nonlocal record
            record = evidence.start(work, context(token), meta)

        record = None
        roster.begin_attempt(work, row, role, name, reserve=reserve)
    else:
        if not current:
            raise Refused("no current host attempt")
        data = None if args.failed else output.read_bytes()
        record = evidence.finish(work, context(current), metadata=meta, output=data, success=not args.failed)
        if not args.failed:
            if not record["allowed"]:
                raise Refused("host evidence conflicts with the assignment")
            roster.finish_attempt(work, row, role, name, current, data)
    print(json.dumps(record, indent=2))
    return 0
