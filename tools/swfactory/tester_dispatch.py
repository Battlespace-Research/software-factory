"""A command tester is a fresh job under the task's existing policy, never a panel vote."""
from __future__ import annotations

import os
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
from swfactory.sessions import Refused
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


def _publish(paths, item, output, data, snap, stem):
    lines = data.decode("utf-8-sig").splitlines()
    if not lines or lines[0] not in ("RESULT: PASS", "RESULT: FAIL", "RESULT: INCOMPLETE"):
        raise Refused("expected RESULT: PASS, FAIL or INCOMPLETE on the first line")
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("xb") as report:
        report.write(data)
    if lines[0] == "RESULT: FAIL" and snap["failure_review"]:
        failed = assessments.failure_ids(data) or ["acceptance"]
        assessments.save_capture(paths.records, item, stem, output.relative_to(paths.records).as_posix(),
                                 1, failed, snap["commits"], snap["changes"])


def run_tester(args, paths, item, session, invoke, sandbox_check):
    """The lead launches the tester. Registration for one lens grants no right to start a tester."""
    task, work = args.artifact, item.path
    stem = assessments.key(item.track, task, "acceptance", args.attempt)
    if (args.decision or args.revision or args.reviewer != "primary" or args.schema or args.fresh
            or args.surface or args.last_task or args.start):
        raise Refused("tester runs use the existing task round and a Markdown report")
    prompt = session_cli.validate_brief(paths, args.prompt).read_text(encoding="utf-8-sig")
    prompt += ("\nReturn the complete report in your final reply. Do not write a report in the project."
               " Start with RESULT: PASS, RESULT: FAIL or RESULT: INCOMPLETE on its own line."
               " If failing, include a separate FAILED test_or_stage_id line for each failure.\n")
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

    with session.job(key, resolve, output=output) if session else nullcontext() as job, \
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
                if ctx:
                    saved = evidence.finish(work, ctx, lead=lead_sample(), observation=result.observation, output=data)
                    closed = True
                    if not saved["allowed"]:
                        raise Refused("tester evidence conflicts with the assignment")
                    print(f"Execution evidence {saved['status']} ({saved['source']})")
                _publish(paths, item, output, data, snap, stem)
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
