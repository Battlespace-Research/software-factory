"""A command tester is a fresh job under the task's existing policy, never a panel vote."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import uuid
from contextlib import nullcontext
from pathlib import Path

from swfactory import assessment_cli, assessments, assignments, evidence, session_cli
from swfactory.adapters import plan_invocation
from swfactory.config import APPS, PROJECT_CONFIG, load_project_config
from swfactory.gitutil import run_git
from swfactory.panel import parse_target_commits
from swfactory.roles import ResolvedRole
from swfactory.sessions import Refused, record_lock, job_digest
from swfactory.targets import target_folder


def _revisions(paths, item, row):
    commits = assessment_cli.tested_commits(paths, item)
    identity = row["identity"]
    expected = parse_target_commits(identity) if "@" in identity else {".": identity}
    if commits.keys() != expected.keys():
        raise Refused("tester target list changed")
    for name, head in commits.items():
        repo = target_folder(paths, name)
        base = expected[name]
        if head != base:
            # In-repo reviews and progress can be committed after a panel.
            if (paths.layout != "in-repo" or name != "."
                    or run_git(repo, "rev-list", "--count", f"HEAD..{base}").strip() != "0"
                    or run_git(repo, "diff", "--name-only", base, head, "--", ".", ":(exclude)sw-factory/work")):
                raise Refused("tester must run on the reviewed code")
        if run_git(repo, "--no-optional-locks", "status", "--porcelain", "--untracked-files=no",
                   "--ignore-submodules=all"):
            raise Refused("the tester needs a clean tracked checkout")
    return commits


def _binding(paths, item, args, output, owned):
    cfg = load_project_config(paths.records / PROJECT_CONFIG)
    settings = cfg.orchestration or {}
    if settings.get("ownership") != owned:
        raise Refused("tester ownership changed")
    row = assignments.latest(item.path, args.artifact)
    if not row or row["round"] != args.round:
        raise Refused("tester needs the current frozen task round")
    assignments.current_policy(cfg, row)
    if args.author and args.author != row["author"]:
        raise Refused("tester author differs from the frozen assignment")
    if output.exists() or output != session_cli._destination(item.path, output.name):
        raise Refused("tester report already exists or destination changed")
    commits = _revisions(paths, item, row)
    return dict(output=str(output), row=row, commits=commits, changes=assessment_cli.tested_changes(paths, commits),
                failure_review=settings.get("failure_review"))


def _validate_report(item, data, snap, stem):
    """Validate before closing the evidence attempt so a native reply can still be corrected."""
    lines = data.decode("utf-8-sig").splitlines()
    if not lines or lines[0] not in ("RESULT: PASS", "RESULT: FAIL", "RESULT: INCOMPLETE"):
        raise Refused("expected RESULT: PASS, FAIL or INCOMPLETE on the first line")
    failed_check = lines[0] == "RESULT: FAIL" and snap["failure_review"]
    if failed_check:
        codes = [int(m[1]) for line in lines if (m := re.fullmatch(r"EXIT CODE:\s*(-?\d+)", line))]
        status = next((code for code in codes if code), None)
        if status is None or not any(line.strip() and not line.startswith(
                ("EXIT CODE:", "<!-- factory:")) for line in lines[1:]):
            raise Refused("the failed tester reply needs the original nonzero EXIT CODE and command output")
        if assessments.capture_path(item.path, stem).exists():
            raise Refused("this acceptance attempt is already captured")
        return status
    return None


def _publish(paths, item, output, data, snap, stem, status):
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as report:
        report.write(data)
    if status is not None:
        failed = assessments.failure_ids(data) or ["acceptance"]
        assessments.save_capture(paths.records, item, stem, output.relative_to(paths.records).as_posix(),
                                 status, failed, snap["commits"], snap["changes"])


def run_tester(args, paths, item, session, invoke, sandbox_check):
    """The lead launches the tester. Registration for one lens grants no right to start a tester."""
    if not args.attempt or args.attempt < 1:
        raise Refused("supply --attempt N for a tester report")
    task, work = args.artifact, item.path
    stem = assessments.key(item.track, task, "acceptance", args.attempt)
    if (args.decision or args.revision or args.reviewer != "primary" or args.schema or args.fresh
            or args.surface or args.last_task or args.start):
        raise Refused("tester runs use the existing task round and a Markdown report")
    prompt = session_cli.validate_brief(paths, args.prompt).read_text(encoding="utf-8-sig")
    prompt += ("\nReturn the complete report in your final reply. Do not write a report in the project."
               " Start with RESULT: PASS, RESULT: FAIL or RESULT: INCOMPLETE on its own line."
               " For each failed command include EXIT CODE: N on its own line with its actual shell exit code."
               " Copy the original check output verbatim and include a FAILED test_or_stage_id line for each failure.\n")
    output = session_cli._destination(work, f"{task}-tester-{args.attempt}.md")
    if output != args.out.resolve():
        raise Refused("tester output differs from the assigned report path")
    key = f"{task}:r{args.round}:tester:{args.attempt}"

    def resolve(_):
        return _binding(paths, item, args, output, session is not None)

    def lead_sample():
        return session.last_lead if session else getattr(args, "lead_evidence", None)

    def authority(job):
        if job:
            return job.publish()
        session_cli.check_unowned(load_project_config(paths.records / PROJECT_CONFIG), args)
        return nullcontext(dict(session=os.getenv("SW_FACTORY_SESSION"), run=None))

    with (session.job(key, resolve, output=output) if session else nullcontext()) as job, \
            tempfile.TemporaryDirectory(prefix="sf-report-") as stage:
        result_file = Path(stage) / output.name
        with authority(job) as actor:
            if job and actor["host"] != APPS[args.host]:
                raise Refused("tester host must be the active lead's host")
            snap = resolve(key)
            row = snap["row"]
            binding = row["policy"]["roles"]["tester"]
            role = ResolvedRole(**binding["fallback" if args.fallback else "resolved"])
            inv = plan_invocation(role, args.host, result_file)
            if inv.kind != "command":
                print("use the configured native tester on this host")
                return 3
            ctx = None
            if row["policy"]["verification"] == "report":
                ctx = evidence.context(row, "tester", f"tester-{args.attempt}", uuid.uuid4().hex, output,
                                       session=actor["session"], run=actor["run"], fallback=args.fallback)
                evidence.start(work, ctx, lead=lead_sample())
        closed = False
        try:
            result = invoke(inv, role, prompt, result_file, sandbox_check=sandbox_check, capture_evidence=True)
            with authority(job) as current:
                if actor["session"] != current["session"] or resolve(key) != snap:
                    raise Refused("tester assignment or checkout changed")
                if not result.ok:
                    raise Refused("tester command failed: " + result.stderr_tail)
                if result.observation and result.observation.session and result.observation.session == actor["session"]:
                    raise Refused("the tester must use a separate session")
                data = result_file.read_bytes()
                try:
                    status = _validate_report(item, data, snap, stem)
                except (Refused, UnicodeError) as exc:
                    # Keep the untouched reply for diagnosis. It cannot count as a tester result.
                    with tempfile.NamedTemporaryFile(prefix="rejected-tester-", suffix=".md", delete=False) as saved:
                        saved.write(data)
                    raise Refused(f"{exc}. Rejected reply retained at {saved.name}") from exc
                if ctx:
                    saved = evidence.finish(work, ctx, lead=lead_sample(), observation=result.observation, output=data)
                    closed = True
                    if not saved["allowed"]:
                        raise Refused("tester evidence conflicts with the assignment")
                    print(f"Execution evidence {saved['status']} ({saved['source']})")
                _publish(paths, item, output, data, snap, stem, status)
        finally:
            if ctx and not closed:
                try:
                    with authority(job):
                        evidence.finish(work, ctx, success=False)
                except (Refused, ValueError, OSError):
                    # Superseded jobs cannot write. A retry always reserves a new token.
                    pass
    print(f"wrote {output}")
    return 0

def native_assignment(paths, item, row, reviewer):
    """The job key binds the reviewed code, configured tester and unique report destination."""
    match = re.fullmatch(r"tester-([1-9][0-9]*)", reviewer)
    if not match:
        raise Refused("expected tester-N for a native tester assignment")
    task = row["artifact"]
    stem = assessments.key(item.track, task, "acceptance", int(match[1]))
    output = session_cli._destination(item.path, f"{task}-{reviewer}.md")
    settings = load_project_config(paths.records / PROJECT_CONFIG).orchestration
    member = assignments.members(row["policy"], "tester")[0]
    role = ResolvedRole(**row["policy"]["roles"]["tester"]["resolved"])
    if plan_invocation(role, role.vendor, output).kind != "subagent":
        raise Refused("use role run for a command tester")
    if output.exists():
        raise Refused("tester report already exists")
    commits = _revisions(paths, item, row)
    return dict(output=str(output), role="tester", reviewer=dict(member, id=reviewer), frozen=row,
                commits=commits, changes=assessment_cli.tested_changes(paths, commits), stem=stem,
                failure_review=settings.get("failure_review"), ownership=settings["ownership"])


def native_evidence(args, paths, item, lead, binding):
    """Only the lead may publish a staged native reply for the same job and tester session."""
    work, row = item.path, binding["frozen"]
    output = Path(binding["output"])
    reviewer = binding["reviewer"]["id"]
    host = lead["host"] if lead else os.getenv("SW_FACTORY_HOST")
    leader = lead["session"] if lead else os.getenv("SW_FACTORY_SESSION")
    run = (lead or {}).get("run")
    session_cli._native_provider(host, binding)
    if not leader or not args.session.strip() or args.session == leader:
        raise Refused("use a separate tester session and identify the current lead")
    if binding["ownership"] != bool(lead) or (lead and lead.get("native_job_digest") != job_digest(binding)):
        raise Refused("native tester assignment changed since begin")
    mode = row["policy"]["verification"]
    if mode == "required" or (args.metadata and mode != "report"):
        raise Refused("native tester metadata requires report mode")
    meta = json.loads(args.metadata.read_text(encoding="utf-8-sig")) if args.metadata else None
    evidence.host_observation(args.session, meta)
    observed = lead.get("evidence") if lead else getattr(args, "lead_evidence", None)
    history = assignments.artifact_dir(work, row["artifact"]) / f"r{row['round']}" / f"tester--{reviewer}"
    receipt = history / "native.json"
    if receipt.resolve() != receipt:
        raise Refused("invalid native tester receipt")
    identity = dict(binding=assignments.digest(binding), leader=leader, run=run, session=args.session)

    def context(token):
        return evidence.context(row, "tester", reviewer, token, output, session=args.session, run=run)

    with record_lock(work, receipt):
        prior = assessments.read(receipt) if receipt.exists() else None
        if args.phase == "start":
            if args.failed or args.reply or (prior and (prior["status"] != "open" or prior["run"] == run)):
                raise Refused("start a fresh tester attempt without a reply")
            session_cli.claim_native_session(work, row, "tester", reviewer, args.session)
            token = uuid.uuid4().hex
            if mode == "report":
                evidence.start(work, context(token), meta, lead=observed)
            record = dict(identity, token=token, status="open")
            assessments.write(receipt, record, replace=bool(prior))
        else:
            if not prior or prior != dict(identity, token=prior.get("token"), status="open"):
                raise Refused("matching native tester start required")
            if bool(args.reply) == args.failed:
                raise Refused("finish needs either an external --reply or --failed")
            data = None if args.failed else session_cli.validate_brief(paths, args.reply).read_bytes()
            if data is not None:
                status = _validate_report(item, data, binding, binding["stem"])
            session_cli.claim_native_session(work, row, "tester", reviewer, args.session)
            if mode == "report":
                result = evidence.finish(work, context(prior["token"]), metadata=meta, output=data,
                                         success=not args.failed, lead=observed)
                if not args.failed and not result["allowed"]:
                    raise Refused("native tester evidence does not match the assignment")
            if data is not None:
                _publish(paths, item, output, data, binding, binding["stem"], status)
            record = dict(prior, status="failed" if args.failed else "complete",
                          output_sha256=hashlib.sha256(data).hexdigest() if data is not None else None)
            assessments.write(receipt, record, replace=True)
    print(json.dumps(record))
    return 0
