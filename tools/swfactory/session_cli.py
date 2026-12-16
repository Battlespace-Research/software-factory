"""Command-line session actions and shared checks for enabled projects."""
from __future__ import annotations

import hashlib
import json
import os
from contextlib import nullcontext
import re
import sys
import tempfile
from pathlib import Path

from swfactory.assignments import artifact_dir, code_identity, latest, current_policy, same_revision
from swfactory import roster, evidence, review_recovery, coordination_cli
from swfactory.mergegate import GATE_FILE
from swfactory.roles import ResolvedRole
from swfactory.config import PROJECT_CONFIG, factory_home, load_project_config
from swfactory.gitutil import GitError, current_branch, ref_exists, run_git
from swfactory.locate import find_project
from swfactory.sessions import HOSTS, Refused, Session, record_lock, save_observation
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
            coordination_cli.add_options(action)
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


def _working_tree(root, scope=()):
    """Porcelain v2 includes staged object IDs. Hash unstaged and untracked content separately."""
    changes = run_git(root, "--no-optional-locks", "status", "--porcelain=v2", "--no-renames",
                      "--untracked-files=all", *scope)
    # A name and dirty flag alone miss further edits to an already dirty file.
    files = run_git(root, "ls-files", "--modified", "--others", "--exclude-standard", "-z", *scope)
    dirty = {}
    for name in filter(None, files.split("\0")):
        path = root / name
        if path.is_symlink():
            dirty[name] = str(path.readlink())
        elif path.is_file():
            with path.open("rb") as stream:
                dirty[name] = hashlib.file_digest(stream, "sha256").hexdigest()
    return changes, dirty


def _root_product(paths):
    """Compare the product independently of commits to unrelated factory work folders."""
    root = paths.root.resolve()
    records = paths.records.resolve()
    scope = ["--", "."]
    if root == records:
        scope.append(":(exclude)sw-factory/work")
    elif records.is_relative_to(root):
        scope.append(":(exclude,literal)" + records.relative_to(root).as_posix())
    revision = run_git(root, "log", "-1", "--format=%H", *scope) if ref_exists(root, "HEAD") else ""
    changes, dirty = _working_tree(root, scope)
    return dict(root_branch=current_branch(root), root_revision=revision,
                root_common=run_git(root, "rev-parse", "--path-format=absolute", "--git-common-dir"),
                root_checkout=run_git(root, "rev-parse", "--absolute-git-dir"),
                root_changes=changes, root_dirty=dirty)


def _snapshot(paths, item):
    progress = item.path / "progress.md"
    first = progress.read_text(encoding="utf-8-sig").splitlines() if progress.exists() else []
    targets = target_heads(paths, item)
    target_state = {}
    for name in targets:
        repo = target_folder(paths, name)
        changes, dirty = _working_tree(repo)
        target_state[name] = dict(branch=current_branch(repo), changes=changes, dirty=dirty)
    return dict(branch=current_branch(paths.records),
                records=run_git(paths.records, "rev-parse", "HEAD") if ref_exists(paths.records, "HEAD") else None,
                targets=targets, target_state=target_state,
                approvals={p.name: _sha(p) for p in sorted((item.path / "approvals").glob("*.md"))},
                changes=run_git(item.path, "--no-optional-locks", "status", "--short", "--", "."),
                pending=next(iter(first), ""), **({} if targets else _root_product(paths)))


def command(args):
    project = args.project or Path.cwd()
    paths = find_project(project.parent if project.is_file() else project)
    cfg = load_project_config(paths.records / PROJECT_CONFIG)
    if not (cfg.orchestration or {}).get("ownership"):
        raise ValueError("enable orchestration.ownership for session commands")
    item = find_work_item(paths.records, args.id)
    if args.action in ("status", "recover", "release", "end", "unregister"):
        session = Session(paths.records, item.id, registry=coordination_cli.registry(paths, cfg, item))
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
        binding = assignment(paths, item, key)
        if args.action == "begin":
            _native_provider(session_host["host"], binding)
        return binding

    if args.action == "register":
        result = session.register(args.worker, args.assignment, resolve)
    elif args.action == "unregister":
        result = session.unregister(args.worker)
    elif args.action == "begin":
        session_host = session.check()["owner"]
        result = session.begin(args.assignment, resolve)
    elif args.action == "end":
        result = session.end(args.assignment)
    elif args.action == "status":
        result = session.status()
    elif args.action == "acquire":
        if cfg.orchestration["verification"] == "required":
            raise Refused("cannot verify this lead directly")
        result = session.acquire(args.host, args.session, snapshot, accept=args.accept_handoff, note=args.note,
                                 machine=args.machine, resources=args.resource)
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
    if role == "tester":
        from swfactory.tester_dispatch import native_assignment
        return native_assignment(paths, item, row, reviewer)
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
        if artifact in ("spec", "plan"):
            raise Refused(f"{artifact}.md changed. Check Status: rev {row['revision']} and start a fresh round.")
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


def validate_brief(paths, prompt: Path) -> Path:
    """Require a separate external brief for every opted-in review provider."""
    path = prompt.resolve()
    if path.is_relative_to(paths.records.resolve()) or path.is_relative_to(paths.root.resolve()):
        raise Refused("use an external self-contained review brief")
    if not path.is_file():
        raise ValueError(f"cannot read the prompt file {path}")
    if path.stat().st_nlink != 1:
        raise Refused("use a separate copy of the review brief")
    return path


def validate_request(args, work, row, due):
    """A malformed request must not save an assignment, invalidate a prior vote or launch a provider."""
    members = [member for member in due.get(args.role, []) if member["id"] == args.reviewer]
    if len(members) != 1:
        raise Refused("no unique assignment for this reviewer and round")
    role = _resolved({"frozen": row, "reviewer": members[0]}, args)
    if role.vendor == "gemini":
        from swfactory.adapters import plan_invocation
        plan_invocation(role, args.host, args.out, args.schema)
    name = roster.report_path(work, row, args.role, args.reviewer).name
    if args.out.resolve() != _destination(work, name):
        raise Refused("output differs from the assignment")
    args.prompt = validate_brief(find_project(work), args.prompt)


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

    def lead_sample():
        return session.last_lead if session else getattr(args, "lead_evidence", None)

    # Always acquire the job guard before the reviewer lock, and release both during execution.
    initial = check()
    from swfactory.adapters import plan_invocation
    command = plan_invocation(args.saved_role, args.host, output, args.schema).kind == "command"
    pending = roster._receipt(item.path, initial, args.role, args.reviewer).with_suffix(".native.json")
    with session.job(key, resolve, worker_ok=True, output=output) if session else nullcontext() as job:
        # A spawn hint must not create even a lock file in the reports directory.
        reservation = record_lock(item.path, pending) if command else nullcontext()
        with (job.publish() if job else nullcontext()) as actor, reservation:
            row = check()
            if row != initial:
                raise Refused("superseded assignment")
            validate_request(args, item.path, row, roster.due(item.path, row)[0])
            # A host spawn instruction has no output yet. Native start reserves its own attempt.
            if not command:
                return handler(args)
            args.capture_evidence = row["policy"]["verification"] == "report"

            def reserve(token):
                ctx = command_context(row, args, output, token, actor)
                evidence.start(item.path, ctx, lead=lead_sample())

            token = roster.begin_attempt(item.path, row, args.role, args.reviewer,
                                         reserve=reserve if args.capture_evidence else None)
            # A new command supersedes any incomplete host handoff for this exact reviewer.
            review_recovery.marker_path(pending).unlink(missing_ok=True)
            pending.unlink(missing_ok=True)
        with tempfile.TemporaryDirectory(prefix="sw-factory-") as stage:
            args.out = Path(stage) / output.name
            code = handler(args)
            with (job.publish() if job else nullcontext()) as actor, record_lock(item.path, pending):
                if not job:
                    check_unowned(load_project_config(paths.records / PROJECT_CONFIG), args)
                if check() != row or roster.open_token(item.path, row, args.role, args.reviewer) != token:
                    raise Refused("superseded assignment or attempt")
                output_bytes = None if code else args.out.read_bytes()
                if args.capture_evidence:
                    ctx = command_context(row, args, output, token, actor)
                    saved = evidence.finish(item.path, ctx, observation=getattr(args, "observation", None),
                                             output=output_bytes, success=code == 0, lead=lead_sample())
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

    with session.job("gate", resolve) if session else nullcontext() as job:
        if job:
            args.gate_job = job
        record_lead(paths, item, args, session, "gate_start")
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
        if not isinstance(raw, dict) or not ({"orchestration", "coordination"} & raw.keys()):
            continue
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        if cfg.orchestration is not None or cfg.coordination_remote:
            raise Refused("render observer prompts to an external staging folder")


def record_lead(paths, item, args, session, action):
    """Record a checked, guarded operation. Observer commands do not call this."""
    sample = session.last_lead if session else getattr(args, "lead_evidence", None)
    if sample and sample["status"] != "off":
        save_observation(paths.records, item, action, sample)


def _observe_lead(cfg, host, session):
    source = os.getenv("SW_FACTORY_LEAD_METADATA")
    metadata = None
    if source and cfg.orchestration["verification"] != "off":
        metadata = json.loads(Path(source).read_text(encoding="utf-8-sig"))
    result = evidence.check_lead(cfg, host, session, metadata)
    if result["status"] != "off":
        result.update(host=host, session_sha256=hashlib.sha256(session.encode()).hexdigest())
    if metadata is not None:
        print(json.dumps({"lead_evidence": result}, sort_keys=True), file=sys.stderr)
    return result


def checked_session(paths, item):
    initial = load_project_config(paths.records / PROJECT_CONFIG)

    def check(host, session):
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        if (not (cfg.orchestration or {}).get("ownership")
                or cfg.coordination_remote != initial.coordination_remote):
            raise Refused("ownership changed during the operation")
        try:
            return _observe_lead(cfg, host, session)
        except ValueError as err:
            raise Refused(str(err)) from err

    return Session(paths.records, item.id, check_lead=check, registry=coordination_cli.registry(paths, initial, item))


def check_unowned(cfg, args):
    if (cfg.orchestration or {}).get("verification", "off") == "off":
        return
    host = os.getenv("SW_FACTORY_HOST") or getattr(args, "host", "")
    session = os.getenv("SW_FACTORY_SESSION")
    if host not in ("codex", "claude", "openai") or not session:
        raise Refused("lead evidence requires SW_FACTORY_HOST (codex, openai or claude) and SW_FACTORY_SESSION")
    try:
        args.lead_evidence = _observe_lead(cfg, host, session)
        return args.lead_evidence
    except ValueError as err:
        raise Refused(str(err)) from err


def command_context(row, args, output, token, actor):
    actor = actor or {"session": os.getenv("SW_FACTORY_SESSION")}
    return evidence.context(row, args.role, args.reviewer, token, output,
                            session=actor["session"], run=actor.get("run"),
                            grant=actor if "assignment" in actor else None, fallback=args.fallback)


def _native_provider(host, binding):
    expected = {"claude": "claude", "codex": "openai", "openai": "openai"}.get(host)
    if not expected or expected != binding["reviewer"]["provider"]:
        raise Refused("only a matching host-managed reviewer can submit native output")


def claim_native_session(work, row, role, reviewer, session):
    """One host session may retry its own vote, never answer for a second assignment."""
    if not session or not session.strip() or session != session.strip():
        raise Refused("expected a native reviewer session ID")
    directory = artifact_dir(work, row["artifact"]) / "native-sessions" / f"r{row['round']}"
    path = directory / (hashlib.sha256(session.encode()).hexdigest() + ".json")
    if not path.resolve().is_relative_to(work.resolve()):
        raise Refused("native reviewer claim outside the item")
    claim = dict(assignment=row["digest"], role=role, reviewer=reviewer)
    with record_lock(work, path):
        if path.exists():
            if json.loads(path.read_bytes()) != claim:
                raise Refused("each independent assignment needs a separate native session")
        else:
            roster._replace(path, json.dumps(claim).encode())


def native_evidence(args, paths=None, item=None, lead=None):
    if not item:
        raise ValueError("evidence requires an opted-in project")
    replace = getattr(args, "replace_stopped_command", None)
    if replace is not None and (args.phase != "start" or args.failed or lead or args.reply):
        raise Refused("replacement requires a reviewer start in report mode with ownership off")
    binding = assignment(paths, item, args.assignment)
    if binding["role"] == "tester":
        if replace is not None:
            raise Refused("cannot replace a tester command")
        from swfactory.tester_dispatch import native_evidence as native_tester
        return native_tester(args, paths, item, lead, binding)
    row = binding["frozen"]
    host = lead["host"] if lead else os.getenv("SW_FACTORY_HOST")
    _native_provider(host, binding)
    leader = lead["session"] if lead else os.getenv("SW_FACTORY_SESSION")
    if not leader or not args.session.strip() or args.session == leader:
        raise Refused("identify a separate native reviewer session")
    capture = row["policy"]["verification"] == "report"
    if row["policy"]["verification"] == "required":
        raise Refused("native execution cannot establish direct evidence")
    if not capture and args.metadata:
        raise ValueError("--metadata requires report mode")
    work, output = item.path, Path(binding["output"])
    role, name = binding["role"], binding["reviewer"]["id"]
    meta = json.loads(args.metadata.read_text(encoding="utf-8-sig")) if args.metadata else None
    evidence.host_observation(args.session, meta)
    run = (lead or {}).get("run")
    observed = lead.get("evidence") if lead else getattr(args, "lead_evidence", None)

    def context(token):
        return evidence.context(row, role, name, token, output, session=args.session, run=run)

    # A receipt alone cannot distinguish a native claim from an in-flight command.
    # Keep the native binding only until completion. Off mode writes no evidence.
    pending = roster._receipt(work, row, role, name).with_suffix(".native.json")
    identity = dict(host=host, leader=leader, session=args.session, run=run, assignment=row["digest"])
    with record_lock(work, pending):
        if assignment(paths, item, args.assignment) != binding:
            raise Refused("superseded assignment")
        current = roster.open_token(work, row, role, name)
        prior = json.loads(pending.read_bytes()) if pending.is_file() else None
        if prior is not None and not isinstance(prior, dict):
            raise ValueError("invalid native attempt record")
        if replace is not None:
            def validate():
                cfg = load_project_config(paths.records / PROJECT_CONFIG)
                if (not capture or not cfg.orchestration or cfg.orchestration["ownership"]
                        or os.getenv("SW_FACTORY_SESSION") != leader or os.getenv("SW_FACTORY_HOST") != host
                        or assignment(paths, item, args.assignment) != binding):
                    raise Refused("replacement requires the original assignment and lead in report mode with ownership off")
                check_unowned(cfg, args)

            validate()
            record = review_recovery.replace(
                work, binding, pending, replace, identity, meta, observed, validate=validate,
                claim=lambda: claim_native_session(work, row, role, name, args.session))
        elif args.phase == "start":
            if review_recovery.unfinished(pending, current):
                raise Refused(f"resume the interrupted replacement for {current} or retry the command")
            if args.failed:
                raise ValueError("--failed requires --phase finish")
            if current and prior and prior.get("token") == current and prior.get("run") == run:
                raise Refused("a host attempt is already open")
            if capture and current and evidence.is_open(work, row, role, name, run):
                if not lead:
                    raise Refused("an attempt is already open. Confirm the command stopped before retrying "
                                  f"--phase start with --replace-stopped-command {current}")
                raise Refused("an attempt is already open")
            record = {"status": "open"}

            def reserve(token):
                nonlocal record
                claim_native_session(work, row, role, name, args.session)
                if capture:
                    record = evidence.start(work, context(token), meta, lead=observed)
                roster._replace(pending, json.dumps(dict(identity, token=token)).encode())

            roster.begin_attempt(work, row, role, name, reserve=reserve)
        else:
            if not current or prior != dict(identity, token=current):
                raise Refused("no matching native attempt")
            claim_native_session(work, row, role, name, args.session)
            data = None if args.failed else output.read_bytes()
            record = {"status": "failed" if args.failed else "complete"}
            if capture:
                record = evidence.finish(work, context(current), metadata=meta, output=data,
                                         success=not args.failed, lead=observed)
            if not args.failed:
                if capture and not record["allowed"]:
                    pending.unlink(missing_ok=True)
                    raise Refused("host evidence conflicts with the assignment")
                roster.finish_attempt(work, row, role, name, current, data)
            pending.unlink(missing_ok=True)
    print(json.dumps(record, indent=2))
    return 0
