"""The ``sw-factory`` command line.

``COMMANDS`` lists every top-level subcommand; the skill lint checks the commands that
factory skills mention against it, so a task that adds a subcommand adds its name here.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import re
import signal
import subprocess
import sys
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import get_args

from swfactory import __version__
from swfactory.adapters import plan_invocation, run_invocation
from swfactory.approvals import ApprovalError, record_approval
from swfactory.review_exception import HELP as EXCEPTION_HELP
from swfactory.config import (
    BRANCHING,
    BUILDS,
    LAYOUTS,
    MODES,
    PROJECT_CONFIG,
    ConfigError,
    RoleTable,
    check_config_report,
    factory_home,
    load_project_config,
    load_role_table,
    load_skills_registry,
)
from swfactory.gitutil import GitError
from swfactory.mergegate import finish_verification, run_gate, run_gate_beside, write_gate_report
from swfactory.panel import (
    code_lines,
    combine,
    format_target_commits,
    latest_reviewed_commit,
    lenses_to_run,
    parse_target_commits,
    render_panel_summary,
    rule_lenses,
    write_panel_summary,
)
from swfactory.prompts import (
    DOC_ROUND_TYPE,
    ROUND,
    ROUND_TYPE,
    MissingValue,
    doc_round_type_text,
    render,
    required_placeholders,
    round_type_text,
)
from swfactory.readiness import SKILL_FILE, SkillHost, check_readiness, find_installed_skills, skill_search_paths
from swfactory.reference import NONE, ReferenceError, none_section, reference_markers, reference_section
from swfactory.reviewmd import ReviewConfig, load_review_md
from swfactory.roles import Vendor, resolve_role
from swfactory import assessment_cli, assignments, roster, session_cli, coordination_cli
from swfactory.sessions import Refused, Session
from swfactory.setup import SetupAnswers, SetupError, setup_project
from swfactory.targets import (
    check_target,
    finish_target,
    read_targets,
    resolve_target_path,
    start_target,
    target_diff,
    target_folder,
    target_heads,
)
from swfactory.locate import ProjectPaths, find_project
from swfactory.tracks import TRACK_PREFIX, track_for_id
from swfactory.workitems import Status, WorkItem, create_work_item, find_work_item, read_status, write_status

COMMANDS: set[str] = {"config", "role", "panel", "work", "approve", "gate", "setup", "skills", "prompt", "target",
                      "efficiency",
                      "session", "assessment", "coordination"}

# Exit codes of ``sw-factory role run`` besides 0 (done) and 1 (the run failed; retry with --fallback).
EXIT_USAGE = 2
EXIT_NOT_A_COMMAND = 3  # a main or subagent role: the caller has to act on what was printed

# Exit codes of ``sw-factory panel combine`` are the panel verdict. A problem that stops it reaching a verdict
# (not a work folder, no REVIEW.md, no git to name the commit) exits EXIT_USAGE with the reason on stderr.
_PANEL_EXIT = {"PASS": 0, "CHANGES": 1, "INCOMPLETE": 2}

# ``sw-factory role resolve`` prints the invocation without a real output file; this stands in.
_PLACEHOLDER_OUT = Path("<out-file>")


@contextlib.contextmanager
def sigterm_as_system_exit() -> Iterator[None]:
    """While active, SIGTERM raises ``SystemExit`` so cleanup code runs (``role run`` kills its child and
    deletes its partial output). The previous handler is restored afterwards. Where a handler cannot be
    installed (a thread other than the main one, a platform without SIGTERM) this does nothing."""

    def handler(signum: int, frame: object) -> None:
        raise SystemExit(128 + signum)

    try:
        previous = signal.signal(signal.SIGTERM, handler)
    except (ValueError, OSError, AttributeError):
        yield
        return
    try:
        yield
    finally:
        signal.signal(signal.SIGTERM, previous)


def _cmd_config_check(args: argparse.Namespace) -> int:
    report = check_config_report(args.project)
    for warning in report.warnings:
        print(f"warning: {warning}")
    if report.errors:
        for problem in report.errors:
            print(problem)
        return 1
    print("config ok")
    return 0


def _print_problems(problems: list[str]) -> int:
    for problem in problems:
        print(problem, file=sys.stderr)
    return EXIT_USAGE


def _load_role_table(project: Path | None) -> RoleTable:
    """The default role table, with the role overrides of a project's sw-factory.yaml when one is given."""
    overrides = None
    if project is not None:
        sw_factory_yaml = project / PROJECT_CONFIG if project.is_dir() else project
        overrides = load_project_config(sw_factory_yaml).role_overrides
    return load_role_table(factory_home() / "config" / "roles.yaml", overrides)


def _sandbox_check(project: Path | None) -> bool:
    """Whether the reviewer sandbox check is on: a project's ``review.sandbox_check`` (default on)."""
    if project is None:
        return True
    return load_project_config(project / PROJECT_CONFIG if project.is_dir() else project).sandbox_check


def _cmd_role_help(args: argparse.Namespace) -> int:
    args.role_parser.print_help()
    return EXIT_USAGE


def _role_project(project: Path | None):
    """Use ambient settings only in projects that opted into profiles."""
    from swfactory.config import _read_yaml
    if project is not None and not project.exists():
        raise FileNotFoundError(f"file not found: {project}")
    if project is not None and project.is_file():
        cfg = load_project_config(project)
        return (project.parent, cfg) if cfg.orchestration is not None else (project, None)
    try:
        records = project_from_option(project).records
    except (FileNotFoundError, ConfigError):
        if project is None:
            return None, None
        raise
    file = records / PROJECT_CONFIG
    if project is None:
        raw = _read_yaml(file)
        if not isinstance(raw, dict) or "orchestration" not in raw:
            return None, None
    cfg = load_project_config(file)
    return records, cfg if cfg.orchestration is not None else None


def _cmd_preview(args: argparse.Namespace) -> int:
    from swfactory.assignments import preview
    try:
        root = project_from_option(args.project).records
        cfg = load_project_config(root / PROJECT_CONFIG)
        rules = load_review_md(root / "REVIEW.md")
        result = preview(cfg, rules, args.host, args.author, args.track, args.round)
    except (ConfigError, OSError, ValueError) as exc:
        return _print_problems([str(exc)])
    print(json.dumps(result, indent=2))
    return 0


def _resolve_request(args: argparse.Namespace):
    from swfactory.assignments import contextual_role
    from swfactory.config import profile_table

    records, cfg = _role_project(args.project)
    if not cfg:
        if args.item or args.artifact or args.decision:
            raise ValueError("item context needs orchestration enabled")
        if records is not None:
            args.project = records
        return resolve_role(_load_role_table(records), args.role, args.host, args.author, args.fallback)
    if args.role_command == "run":
        raise ValueError("profile execution requires assignment dispatch support")
    if bool(args.item) != bool(args.artifact):
        raise ValueError("--item and --artifact go together")
    if args.item:
        work = find_work_item(records, args.item).path
        return contextual_role(work, cfg, args.artifact, args.role, args.host, args.author,
                               args.fallback, args.decision)
    if args.decision:
        raise ValueError("--decision requires an item and artifact")
    return resolve_role(profile_table(cfg, args.host), args.role, args.host, args.author, args.fallback)


def _cmd_role_resolve(args: argparse.Namespace) -> int:
    try:
        r = _resolve_request(args)
        inv = plan_invocation(r, args.host, _PLACEHOLDER_OUT)
    except (OSError, GitError, ValueError) as err:
        return _print_problems([str(err)])
    except ConfigError as err:
        return _print_problems(err.problems)
    print(json.dumps({"resolved": asdict(r), "invocation": asdict(inv)}, indent=2))
    return 0


def _cmd_role_run(args: argparse.Namespace) -> int:
    try:
        r = getattr(args, 'saved_role', None) or _resolve_request(args)
        inv = plan_invocation(r, args.host, args.out, args.schema)
        if getattr(args, "coordinated_role", False) and inv.sandbox != "read-only":
            if not hasattr(args, "check_claim"):
                raise Refused("supply --item and a current claim for writable role dispatch")
            args.check_claim()
        if inv.kind == "main":
            print(f"run role {r.role} in the main session")
            return EXIT_NOT_A_COMMAND
        if inv.kind == "subagent":
            if inv.agent is None:
                print(f"spawn subagent for role {r.role} with model {inv.model_alias} "
                      "(no dedicated agent is defined for this role)")
            else:
                print(f"spawn subagent {inv.agent} with model {inv.model_alias}")
            return EXIT_NOT_A_COMMAND
        try:
            prompt_text = args.prompt.read_text(encoding="utf-8-sig")
        except OSError as err:
            return _print_problems([f"cannot read the prompt file {args.prompt}: {err}"])
        options = {"capture_evidence": True} if getattr(args, "capture_evidence", False) else {}
        result = run_invocation(inv, r, prompt_text, args.out, sandbox_check=_sandbox_check(args.project), **options)
        args.observation = getattr(result, "observation", None)
    except (OSError, GitError, ValueError) as err:
        return _print_problems([str(err)])
    except ConfigError as err:
        return _print_problems(err.problems)
    if result.ok:
        if not hasattr(args, "saved_role"):
            print(f"wrote {result.out_path}")
        return 0
    print(f"role run failed: {r.role} ({r.model}): {result.stderr_tail}", file=sys.stderr)
    if result.suggest_fallback and not args.fallback:
        print("retry with --fallback to use the role's fallback binding", file=sys.stderr)
    return 1


def _cmd_panel_help(args: argparse.Namespace) -> int:
    args.panel_parser.print_help()
    return EXIT_USAGE


def _head_commit(root: Path) -> str:
    """The full SHA of HEAD in the project at ``root``; raises ``RuntimeError`` saying why there is none."""
    problem = f"cannot read HEAD of {root} to name the reviewed commit (pass --commit)"
    try:
        done = subprocess.run(["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired) as err:
        raise RuntimeError(f"{problem}: {err}") from None
    sha = done.stdout.strip()
    if done.returncode != 0 or not sha:
        raise RuntimeError(f"{problem}: {done.stderr.strip() or 'git printed nothing'}")
    return sha


def _reviewed_commit(work_dir: Path) -> str:
    """What a panel summary records as the commit under review: HEAD of the project, or in the beside layout
    each target's HEAD (the records repo's own HEAD is not product code)."""
    paths = project_from_option(work_dir)
    if load_project_config(paths.records / PROJECT_CONFIG).orchestration is not None:
        item = find_work_item(paths.records, work_dir.resolve().name)
        return assignments.code_identity(paths, item)
    if paths.layout != "beside":
        return _head_commit(paths.records)
    item = find_work_item(paths.records, work_dir.resolve().name)
    heads = target_heads(paths, item)
    if not heads:
        raise ValueError(f"{item.id} has no targets to review; run `sw-factory target start {item.id} <path>` first")
    return format_target_commits(heads)


def _print_text(text: str) -> None:
    """Print ``text``, replacing any character the console's encoding cannot show. An uncaught
    ``UnicodeEncodeError`` would exit 1, which ``panel combine`` uses to say CHANGES."""
    encoding = getattr(sys.stdout, "encoding", None) or "utf-8"
    sys.stdout.write(text.encode(encoding, errors="replace").decode(encoding, errors="replace"))


def _task_lenses(
    args: argparse.Namespace, work_dir: Path, head: str | None = None
) -> tuple[ReviewConfig, list[str], dict[str, str], list[str]]:
    """The project's REVIEW.md, the lenses of the work item's track that its ``when`` rules let review this task,
    those they keep off (lens -> why) and those that review the whole item's change (F26). ``head`` is the commit
    under review (HEAD when None), measured from ``--start`` for a ``code-lines`` rule. In the beside layout the
    lines are counted in each target, from its recorded start, and ``head`` is ``<path>@<sha>, ...``."""
    track = track_for_id(work_dir.resolve().name)
    paths = project_from_option(work_dir)
    root = paths.records
    cfg = load_review_md(root / "REVIEW.md")
    lenses = cfg.tracks.get(track)
    if lenses is None:
        raise ConfigError([f"{root / 'REVIEW.md'} lists no lenses for the '{track}' track (add it under tracks)"])
    rules = cfg.when.get(track, {})
    lines = None
    if any(rule.kind == "code-lines" for rule in rules.values()):
        project = load_project_config(root / PROJECT_CONFIG)
        left_out = [*project.generated, *cfg.ignore]
        if project.layout == "beside" or (project.orchestration is not None and read_targets(work_dir)):
            targets = read_targets(work_dir)
            if not targets:
                raise ValueError(f"{work_dir.name} has no targets to count lines in; run `sw-factory target start` first")
            ends = parse_target_commits(head) if head else {}
            lines = sum(
                code_lines(target_folder(paths, t.path), t.start, ends.get(t.path, "HEAD"), left_out) for t in targets
            )
        else:
            if args.start is None:
                raise ValueError(
                    f"REVIEW.md runs a lens of the {track} track only above a number of lines of code: "
                    "pass --start <the commit the change starts from>"
                )
            lines = code_lines(root, args.start, head or "HEAD", left_out)
    run, off, whole = rule_lenses(lenses, rules, args.surface, args.last_task, lines)
    if not run:
        raise ValueError(f"no lens of the {track} track runs on this task ({', '.join(off)} are kept off by their rules)")
    return cfg, run, off, whole


def _freeze(args, item, cfg):
    if not args.artifact or not args.round:
        raise ValueError("supply --artifact and --round for this assignment")
    work = item.path

    def validate(work, row, due):
        if args.role_command == "run":
            session_cli.validate_request(args, work, row, due)

    if args.artifact in ("spec", "plan"):
        from swfactory.document_panel import document_identity, document_roles
        from swfactory.document_revision import parse_revision
        revision = parse_revision(args.revision)
        identity = document_identity(work, args.artifact, args.revision)
        return assignments.freeze(work, cfg, args.artifact, args.round, args.host, args.author,
                                  identity, document_roles(work), revision=revision,
                                  decision=args.decision, fresh=args.fresh, before_save=validate)
    if args.revision is not None:
        raise ValueError("--revision requires a document")
    identity = _reviewed_commit(work)
    _, lenses, _, _ = _task_lenses(args, work, identity)
    roles = ["lens-" + lens for lens in lenses]
    rules = dict(surface=args.surface, last_task=args.last_task, start=args.start)
    return assignments.freeze(work, cfg, args.artifact, args.round, args.host, args.author,
                              identity, roles, decision=args.decision, fresh=args.fresh, rules=rules, before_save=validate)


def _cmd_freeze(args):
    raise ValueError("role freeze requires orchestration")


def _code_inputs(work, cfg, row):
    assignments.current_policy(cfg, row)
    rules = dict(surface=False, last_task=False, start=None)
    rules.update(row.get("rules", {}))
    review, names, off, _ = _task_lenses(argparse.Namespace(**rules), work, row["identity"])
    return review.nit_cap, ["lens-" + n for n in names], off


def _combine_review(args, cfg):
    work = args.work_dir
    if args.document:
        from swfactory.document_panel import document_panel
        from swfactory.verdict import DEFAULT_NIT_CAP
        if not args.revision or args.commit is not None:
            raise ValueError("document combine requires --revision and excludes --commit")
        review = project_from_option(work).records / "REVIEW.md"
        cap = load_review_md(review).nit_cap if review.is_file() else DEFAULT_NIT_CAP
        row, result, text = document_panel(work, args.document, args.revision, args.round, nit_cap=cap)
        assignments.current_policy(cfg, row)
        return _save_combined(work, row, result, text, cfg)
    if args.revision is not None or args.task in ("spec", "plan"):
        raise ValueError("use --document and --revision for spec or plan")
    row = assignments.read_round(work, args.task, args.round)
    if args.fresh and not row.get("fresh"):
        raise ValueError("fresh panel requires a frozen fresh round")
    if (not assignments.same_revision(row["identity"], _reviewed_commit(work))
            or args.commit and not assignments.same_revision(row["identity"], args.commit)):
        raise ValueError("review target differs from the frozen assignment")
    cap, roles, off = _code_inputs(work, cfg, row)
    result, text = roster.aggregate(work, row, roles, nit_cap=cap, not_run=off)
    return _save_combined(work, row, result, text, cfg)


def _save_combined(work, row, result, text, cfg):
    path = roster.save(work, row, text)
    if result.verdict == "CHANGES" and row["round"] >= cfg.max_rounds:
        _print_text(f"Save the disposition in reviews/disposition-{row['artifact']}-r{row['round']}.md\n")
        _print_text("Record the approver's name followed by ': ' and the following exact text, with a reason.\n")
        _print_text("Decision text for explicit owner acceptance only: "
                    + assignments.acceptance_text(work, row, summary=text) + "\n")
    _print_text(text)
    _print_text(f"wrote {path}\n")
    return _PANEL_EXIT[result.verdict]


def _cmd_panel_lenses(args: argparse.Namespace) -> int:
    """Print the lenses to run in this round, one per line, then comment lines: ``# whole change`` for a lens that
    reviews the whole item's change, ``# carried`` per carried lens and ``# not run`` per lens its rule keeps off."""
    work_dir: Path = args.work_dir
    if not work_dir.is_dir():
        return _print_problems([f"{work_dir} is not a folder"])
    try:
        project = load_project_config(project_from_option(work_dir).records / PROJECT_CONFIG)
        row = assignments.latest(work_dir, args.task) if project.orchestration is not None else None
        preview = ""
        if row and row["round"] == args.round:
            rules = dict(surface=False, last_task=False, start=None)
            rules.update(row.get("rules", {}))
            cfg, lenses, off, whole = _task_lenses(argparse.Namespace(**rules), work_dir, row["identity"])
        else:
            cfg, lenses, off, whole = _task_lenses(args, work_dir)
        if project.orchestration is None:
            run, carried = lenses_to_run(work_dir, args.task, args.round, lenses, args.fresh, cfg.nit_cap)
        else:
            if row and row["round"] == args.round:
                assignments.current_policy(project, row)
                if args.fresh and not row.get("fresh"):
                    raise ValueError("fresh panel requires a frozen fresh round")
                due, prior = roster.due(work_dir, row)
                run = [role.removeprefix("lens-") for role in due]
                carried = {role.removeprefix("lens-"): n for role, n in prior.items()}
            else:
                run, carried = lenses, {}
                preview = "# round not frozen, carry is unknown until role freeze\n"
    except ConfigError as err:
        return _print_problems(err.problems)
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    _print_text(
        preview + "".join(f"{lens}\n" for lens in run)
        + "".join(f"# whole change: {lens} (from the start of the item, or of the Epic milestone)\n" for lens in whole if lens in run)
        + "".join(f"# carried: {lens} (passed in round {r})\n" for lens, r in carried.items())
        + "".join(f"# not run: {lens} ({why})\n" for lens, why in off.items())
    )
    return 0


def _cmd_panel_combine(args: argparse.Namespace) -> int:
    work_dir: Path = args.work_dir
    if not work_dir.is_dir():
        return _print_problems([f"{work_dir} is not a folder"])
    try:
        project = load_project_config(project_from_option(work_dir).records / PROJECT_CONFIG)
        if project.orchestration is not None:
            return _combine_review(args, project)
        if args.document or args.revision is not None:
            raise ValueError("document combine requires orchestration")
        cfg, lenses, off, _ = _task_lenses(args, work_dir, args.commit)
        commit = args.commit if args.commit is not None else _reviewed_commit(work_dir)
        result = combine(work_dir, args.task, args.round, lenses, commit, cfg.nit_cap, fresh=args.fresh, not_run=off)
        path = write_panel_summary(work_dir, args.task, args.round, result)
    except ConfigError as err:
        return _print_problems(err.problems)
    except (ValueError, OSError, RuntimeError, GitError) as err:
        return _print_problems([str(err)])
    _print_text(render_panel_summary(result))
    _print_text(f"wrote {path}\n")
    return _PANEL_EXIT[result.verdict]


def _cmd_work_help(args: argparse.Namespace) -> int:
    args.work_parser.print_help()
    return EXIT_USAGE


def project_from_option(project: Path | None) -> ProjectPaths:
    """The project a command acts on: ``--project`` (a folder or its sw-factory.yaml), else the one around the
    current folder."""
    if project is None:
        return find_project(Path.cwd())
    return find_project(project.parent if project.is_file() else project)


def _print_warnings(warnings: list[str]) -> None:
    """Each warning as ``warning: <text>`` on stderr (a departure from the factory's defaults, not a failure)."""
    for warning in warnings:
        print(f"warning: {warning}", file=sys.stderr)


def _work_project_root(project: Path | None) -> Path:
    return project_from_option(project).records


def _cmd_work_new(args: argparse.Namespace) -> int:
    try:
        root = _work_project_root(args.project)
        cfg = load_project_config(root / PROJECT_CONFIG)
        item = create_work_item(root, cfg, args.track, args.slug, args.title)
    except ConfigError as err:
        return _print_problems(err.problems)
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    folder = item.path.relative_to(root).as_posix()
    warnings = [*cfg.warnings, *item.warnings]
    _print_warnings(warnings)
    print(json.dumps({"id": item.id, "track": item.track, "slug": item.slug, "title": item.title,
                      "branch": item.branch, "folder": folder, "warnings": warnings}, indent=2))
    return 0


def _print_status(item: WorkItem, status: Status) -> None:
    """The work item's Status as JSON. Like ``role resolve`` this is ASCII-only, so it reads the same whatever
    encoding the console or pipe uses (a Status line printed raw would carry a middle dot)."""
    print(json.dumps({"id": item.id, **asdict(status)}, indent=2))


def _cmd_work_status(args: argparse.Namespace) -> int:
    try:
        item = find_work_item(_work_project_root(args.project), args.id)
        status = read_status(item.path)
    except (ValueError, OSError) as err:
        return _print_problems([str(err)])
    _print_status(item, status)
    return 0


def _cmd_work_set_status(args: argparse.Namespace) -> int:
    try:
        item = find_work_item(_work_project_root(args.project), args.id)
        status = write_status(item.path, args.stage, args.state, args.next, args.note)
    except (ValueError, OSError) as err:
        return _print_problems([str(err)])
    _print_status(item, status)
    return 0


def _target_item(args: argparse.Namespace) -> tuple[ProjectPaths, WorkItem]:
    paths = project_from_option(args.project)
    return paths, find_work_item(paths.records, args.id)


def _cmd_target_help(args: argparse.Namespace) -> int:
    args.target_parser.print_help()
    return EXIT_USAGE


def _cmd_target_start(args: argparse.Namespace) -> int:
    try:
        paths, item = _target_item(args)
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        state = start_target(paths, cfg, item, args.path, args.allow_dirty)
    except ConfigError as err:
        return _print_problems(err.problems)
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    print(json.dumps(asdict(state), indent=2))
    return 0


def _cmd_target_check(args: argparse.Namespace) -> int:
    try:
        paths, item = _target_item(args)
        wanted = [args.path] if args.path else [s.path for s in read_targets(item.path)]
        results = [check_target(paths, item, path, args.fix) for path in wanted]
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    print(json.dumps({"id": item.id, "targets": [asdict(r) for r in results]}, indent=2))
    return 0 if all(r.ok for r in results) else 1


def _cmd_target_finish(args: argparse.Namespace) -> int:
    try:
        paths, item = _target_item(args)
        path = resolve_target_path(paths.root, args.path)
        on = finish_target(paths, item, path, args.delete_branch)
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    print(json.dumps({"id": item.id, "path": path, "on": on}, indent=2))
    return 0


def _cmd_target_diff(args: argparse.Namespace) -> int:
    try:
        paths, item = _target_item(args)
        text = target_diff(paths, item)
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    _print_text(text)
    return 0


def _cmd_target_list(args: argparse.Namespace) -> int:
    try:
        paths, item = _target_item(args)
        heads = target_heads(paths, item)
        entries = [{**asdict(s), "head": heads[s.path]} for s in read_targets(item.path)]
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    print(json.dumps({"id": item.id, "targets": entries}, indent=2))
    return 0


def _cmd_approve(args: argparse.Namespace) -> int:
    quote = args.quote
    if args.quote_file is not None:  # the words come from a file, so no shell has quoted them on the way in
        try:
            quote = args.quote_file.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError:
            return _print_problems([f"cannot read the quote file {args.quote_file}: it is not UTF-8 text"])
        except OSError as err:
            return _print_problems([f"cannot read the quote file {args.quote_file}: {err}"])
    try:
        root = project_from_option(args.project).records
        cfg = load_project_config(root / PROJECT_CONFIG)
        item = find_work_item(root, args.id)
        record = record_approval(
            item.path, cfg, args.artifact, args.rev, quote, args.approver, args.commit, args.host, args.session,
            accept_unresolved=args.accept_unresolved,
        )
    except ApprovalError as err:  # refused: exit 1, so a caller can tell this from a command that could not run
        print(err, file=sys.stderr)
        return 1
    except ConfigError as err:
        return _print_problems(err.problems)
    except (ValueError, OSError) as err:
        return _print_problems([str(err)])
    warnings = [*cfg.warnings, *record.warnings]
    _print_warnings(warnings)
    print(json.dumps({"path": str(record.path), "warnings": warnings}, indent=2))
    return 0


def _reviewed_task(args, paths, item):
    """Verify the newest required roster even when the command specifies a commit."""
    from swfactory.review_gate import latest_code, require_code

    try:
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        if cfg.orchestration is None:
            raise ValueError("orchestration changed during the gate")
        row = latest_code(item.path)
        cap, roles, off = _code_inputs(item.path, cfg, row)
        check = require_code(item.path, cfg, row, roles, args.reviewed_commit, nit_cap=cap,
                             not_run=off, decision=args.accept_unresolved)
        targets = read_targets(item.path)
        if targets or "@" in check.identity:
            if set(parse_target_commits(check.identity)) != {target.path for target in targets}:
                raise ValueError("target list differs from the reviewed assignment")
        return check
    except (ValueError, OSError, GitError) as err:
        raise Refused(f"gate needs a current task panel: {err}") from err


def _cmd_efficiency(args: argparse.Namespace) -> int:
    paths = project_from_option(args.project)
    if args.operation == "plan":
        from swfactory.efficiency import plan
        cfg = load_project_config(paths.records / PROJECT_CONFIG)
        item = find_work_item(paths.records, args.id)
        result = plan(paths, cfg, item, json.loads(args.input.read_text(encoding="utf-8-sig")))
    else:
        from swfactory.findings import summarize
        result = summarize(load_review_md(paths.records / "REVIEW.md"), args.sources)
    print(json.dumps(result, indent=2))
    return 0


def _cmd_gate(args: argparse.Namespace) -> int:
    from swfactory.full_verification import RECEIPT
    from swfactory.sessions import record_lock

    if args.reuse_full and (args.no_verify or args.verified_by is not None
                            or args.verified_at is not None or args.milestone is not None):
        return _print_problems(["--reuse-full requires a final full gate without manual citation"])
    paths = project_from_option(args.project)
    item = find_work_item(paths.records, args.id)
    with record_lock(item.path, item.path / RECEIPT):
        return _locked_gate(args, paths, item)


def _locked_gate(args, paths, item):
    from swfactory.full_verification import Evidence

    try:
        root = paths.records
        cfg = load_project_config(root / PROJECT_CONFIG)
        reviewed = args.reviewed_commit
        if cfg.orchestration is not None:
            check = _reviewed_task(args, paths, item)
            reviewed = check.identity
        elif args.accept_unresolved is not None:
            raise Refused("--accept-unresolved requires orchestration and final-round CHANGES")
        if reviewed is None:
            reviewed = latest_reviewed_commit(item.path, cfg.max_rounds)
            if reviewed is None:  # exit 1, like a failed gate: the work is not ready to merge
                print(
                    f"no passing panel summary found for {item.id} under {item.path / 'reviews'} "
                    "(run the review panel, or name the reviewed commit with --reviewed-commit)",
                    file=sys.stderr,
                )
                return 1
        if (args.verified_by is None) != (args.verified_at is None):
            return _print_problems(["--verified-by and --verified-at go together: the report and the commit it tested"])
        if args.verified_by is not None and args.no_verify:
            return _print_problems(["--verified-by cites an earlier run; leave out --no-verify"])
        verified = (args.verified_by, args.verified_at) if args.verified_by is not None else None
        options = {"run_verify": not args.no_verify, "builds_approved": args.builds_approved, "verified": verified}
        failures = None
        if args.milestone is not None and (not (cfg.orchestration or {}).get("failure_review")
                                           or args.no_verify or verified):
            raise Refused("--milestone needs a full verification run with failure assessment enabled")
        if (cfg.orchestration or {}).get("failure_review") and not args.no_verify and not verified:
            from swfactory.gate_capture import FailedChecks
            failures = FailedChecks(paths, item, milestone=args.milestone)
            options["capture"] = failures.collect
        target_gate = cfg.layout == "beside" or (cfg.orchestration is not None and "@" in reviewed)
        def guard_retirement():
            if hasattr(args, "check_claim"):
                args.check_claim()
            if hasattr(args, "gate_job"):
                return args.gate_job.publish()
            if cfg.orchestration is not None:
                session_cli.check_unowned(load_project_config(root / PROJECT_CONFIG), args)
            return contextlib.nullcontext()

        evidence = Evidence(paths, item, cfg, target_gate=target_gate, enabled=args.reuse_full, guard=guard_retirement)
        if args.reuse_full:
            evidence.lookup()
        options["evidence"] = evidence
        if target_gate:
            report = run_gate_beside(paths, cfg, item, reviewed, args.spot_check, **options)
        else:
            report = run_gate(root, cfg, item, reviewed, args.spot_check, **options)
        with guard_retirement():
            if cfg.orchestration is not None:
                if _reviewed_task(args, paths, item) != check:
                    raise Refused("review changed while the gate ran")
                if check.exception:
                    check.archive(item.path)
                    if _reviewed_task(args, paths, item) != check:
                        raise Refused("review changed while saving the owner exception")
                    report.exception = check.exception
                owner = args.gate_job.session if hasattr(args, "gate_job") else None
                session_cli.record_lead(paths, item, args, owner, "gate_publish")
            if args.reuse_full:
                finish_verification(report, evidence)
            path = write_gate_report(item.path, report)
            if failures:
                failures.publish()
    except ConfigError as err:
        return _print_problems(err.problems)
    except (ValueError, OSError, GitError) as err:
        return _print_problems([str(err)])
    _print_warnings(cfg.warnings)
    _print_text(f"{path}\n")
    _print_text(f"GATE: {'PASS' if report.ok else 'FAIL'}\n")
    return 0 if report.ok else 1


def _cmd_setup(args: argparse.Namespace) -> int:
    repo = Path.cwd()
    answers = SetupAnswers(
        project=args.project,
        verify_quick=args.verify_quick,
        verify_full=args.verify_full,
        approvers=args.approver,
        base_branch=args.base,
        branching=args.branching,
        work_branch=args.work_branch,
        builds=args.builds,
        mode=args.mode,
        layout=args.layout,
        records=args.records,
    )
    try:
        result = setup_project(repo, answers)
    except (SetupError, OSError) as err:
        return _print_problems([str(err)])

    def shown(path: Path) -> str:  # relative to the product when it sits inside it, else absolute
        try:
            return path.relative_to(repo).as_posix()
        except ValueError:
            return path.as_posix()

    print(json.dumps({
        "created": [shown(path) for path in result.created],
        "updated": [shown(path) for path in result.updated],
        "conflicts": result.conflicts,
    }, indent=2))
    return 0


def _cmd_skills_help(args: argparse.Namespace) -> int:
    args.skills_parser.print_help()
    return EXIT_USAGE


def _cmd_skills_check(args: argparse.Namespace) -> int:
    project: Path | None = args.project
    try:
        table = _load_role_table(project)  # a project's role overrides can change who runs unattended
        registry = load_skills_registry(factory_home() / "config" / "skills.yaml")
    except ConfigError as err:
        return _print_problems(err.problems)
    if project is not None and project.is_file():
        project = project.parent  # --project was the sw-factory.yaml; the skill folders sit next to it
    home = args.home if args.home is not None else Path.home()
    report = check_readiness(registry, table, args.host, home, project)
    for skill in report.present:
        print(f"present {skill}")
    for skill, fallback in report.missing:
        if fallback is None:
            note = "no fallback"
        else:
            note = f"fallback {fallback}: {'installed' if fallback in report.installed_fallbacks else 'not installed'}"
        print(f"missing {skill} ({note})")
    for skill in report.interactive_in_unattended:
        print(f"interactive {skill} (registered for a subagent or headless role)")
    print("skills ok" if report.ok else "skills not ready")
    return 0 if report.ok else 1


def _cmd_skills_path(args: argparse.Namespace) -> int:
    project: Path | None = args.project
    if project is not None:
        if not project.exists():
            return _print_problems([f"--project {project}: not found"])
        if project.is_file():
            project = project.parent  # --project was the sw-factory.yaml; the skill folders sit next to it
    home = args.home if args.home is not None else Path.home()
    folder = find_installed_skills(skill_search_paths(args.host, home, project)).get(args.name)
    if folder is None:
        print("none")
        return 1
    path = os.path.abspath(folder / SKILL_FILE)
    try:
        print(path)
    except UnicodeEncodeError:  # a path with a character replaced would name the wrong file
        return _print_problems([f"the path of {args.name} cannot be shown in this console's encoding: {path!a}"])
    return 0


def _cmd_prompt_help(args: argparse.Namespace) -> int:
    args.prompt_parser.print_help()
    return EXIT_USAGE


_SET_ITEM = re.compile(r"(\w+)=(.*)", re.ASCII | re.DOTALL)


def _template_path(raw: Path) -> Path:
    """TEMPLATE as given when it is absolute or exists from the current folder; otherwise the same relative path
    in the factory checkout, so a skill can name ``prompts/tester-brief.md`` from inside any project."""
    if raw.is_absolute() or raw.exists():
        return raw
    return factory_home() / raw


_REFERENCE_PLACEHOLDER = "reference_skill"


def _reference_value(args: argparse.Namespace) -> tuple[str | None, list[str]]:
    """The text that fills ``{{reference_skill}}`` from ``--reference-skill``, or the problems that stop it.

    The skill must be registered for the lens's role in ``config/skills.yaml``; its registry entry says which
    extra files to inline and which fallback to use. Only the host app's user-level skill folders are searched."""
    name = args.reference_skill
    if name == NONE:
        return none_section().text, []
    if args.lens is None:
        return None, ["--reference-skill needs --lens (and --from-review-md): the lens's role registers the skill"]
    if args.host is None:
        return None, ["--reference-skill needs --host claude or --host codex: the app whose skill folders to search"]
    try:
        registry = load_skills_registry(factory_home() / "config" / "skills.yaml")
    except ConfigError as err:
        return None, err.problems
    role = f"lens-{args.lens}"
    entry = next((skill for skill in registry.get(role, []) if skill.name == name), None)
    if entry is None:
        return None, [f"--reference-skill {name}: config/skills.yaml registers no skill '{name}' for {role}"]
    home = args.home if args.home is not None else Path.home()
    try:
        return reference_section(entry, args.host, home).text, []
    except ReferenceError as err:
        return None, [f"--reference-skill {name}: {err}"]


def _prompt_values(args: argparse.Namespace) -> tuple[dict[str, str], dict[str, str], list[str]]:
    """The values from ``--set``, ``--from-review-md`` and ``--reference-skill``, where each came from, and every
    problem with them."""
    values: dict[str, str] = {}
    source: dict[str, str] = {}
    problems: list[str] = []
    for item in args.set:
        match = _SET_ITEM.fullmatch(item)
        if match is None:
            problems.append(f"--set {item!r}: write NAME=VALUE, NAME being letters, digits and _")
            continue
        name, value = match.groups()
        if name in values:
            problems.append(f"--set {name} is given twice")
        if name == _REFERENCE_PLACEHOLDER:
            problems.append(f"--set {name}: the reference skill is filled by --reference-skill NAME (or none)")
        if name in (ROUND_TYPE, DOC_ROUND_TYPE):
            problems.append(f"--set {name}: the round's type is filled from --set round=N (and --full-review)")
        values[name], source[name] = value, f"--set {name}"
    if (args.from_review_md is None) != (args.lens is None):
        problems.append("--from-review-md and --lens go together: the lens names the checklist to fill")
    if (args.host is not None or args.home is not None) and args.reference_skill is None:
        problems.append("--host and --home go with --reference-skill: they say where to find the skill")
    if args.reference_skill is not None and not problems:
        text, reference_problems = _reference_value(args)
        problems += reference_problems
        if text is not None:
            values[_REFERENCE_PLACEHOLDER], source[_REFERENCE_PLACEHOLDER] = text, "--reference-skill"
    if problems or args.from_review_md is None:
        return values, source, problems
    try:
        cfg = load_review_md(args.from_review_md)
    except ConfigError as err:
        return values, source, err.problems
    if args.lens not in cfg.lenses:
        return values, source, [f"{args.from_review_md}: it has no lens '{args.lens}' (it has {', '.join(cfg.lenses)})"]
    for name, value in (("lens", args.lens), ("checklist", cfg.lenses[args.lens]), ("nit_cap", str(cfg.nit_cap))):
        if name in values:
            problems.append(f"--set {name} clashes with --from-review-md, which fills {name}")
        values[name], source[name] = value, "--from-review-md"
    return values, source, problems


def _round_type_value(values: dict[str, str], full_review: bool, document: bool) -> tuple[str | None, list[str]]:
    """The text that fills ``{{round_type}}`` (or ``{{doc_round_type}}`` for a ``document``), from the ``round``
    value (F24), or the problems that stop it."""
    raw = values.get(ROUND)
    if raw is None:
        return None, []  # reported as a missing value, with a hint
    if not raw.isascii() or not raw.isdigit() or int(raw) < 1:
        return None, [f"--set round={raw}: the round is a whole number, 1 or more"]
    return (doc_round_type_text(int(raw)) if document else round_type_text(int(raw), full=full_review)), []


def _cmd_prompt_render(args: argparse.Namespace) -> int:
    values, source, problems = _prompt_values(args)
    if problems:
        return _print_problems(problems)
    template = _template_path(args.template)
    try:
        placeholders = required_placeholders(template)
        kind = next((name for name in (ROUND_TYPE, DOC_ROUND_TYPE) if name in placeholders), None)
        if kind is not None:
            text, round_problems = _round_type_value(values, args.full_review, kind == DOC_ROUND_TYPE)
            if round_problems:
                return _print_problems(round_problems)
            if text is not None:
                values[kind], source[kind] = text, "--set round"
            placeholders = placeholders | {ROUND}  # the round fills the round's type even where the text never names it
        if args.full_review and kind != ROUND_TYPE:
            return _print_problems([f"--full-review: {template.name} has no {{{{{ROUND_TYPE}}}}} placeholder"])
        unused = sorted(values.keys() - placeholders)
        if unused:  # a typo, or the wrong template: either way the prompt would not say what the caller meant
            return _print_problems(
                [f"{template.name} has no {{{{{name}}}}} placeholder (given by {source[name]})" for name in unused]
            )
        text = render(template, values)
    except MissingValue as err:
        hint = "pass --set NAME=VALUE for each"
        for name in {ROUND_TYPE, DOC_ROUND_TYPE} & set(err.names):
            hint += f", and --set round=N for {name}"
        if _REFERENCE_PLACEHOLDER in err.names:
            hint += ", and --reference-skill NAME (or none) for reference_skill"
        return _print_problems([f"{err} ({hint})"])
    except (OSError, UnicodeDecodeError) as err:
        return _print_problems([f"cannot read the template {template}: {err}"])
    markers = reference_markers(text)
    expected = 0 if args.reference_skill is None else 1
    if len(markers) != expected:  # a checklist or value with a marker of its own would fake the review's provenance
        return _print_problems([
            f"the rendered prompt has {len(markers)} '<!-- reference: ... -->' lines; it may have {expected}, "
            "the one --reference-skill writes"
        ])
    try:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(text, encoding="utf-8", newline="\n")
    except OSError as err:
        return _print_problems([f"cannot write {args.out}: {err}"])
    _print_text(f"wrote {args.out}\n")
    if args.reference_skill is not None:
        _print_text(f"reference: {markers[0] if markers else NONE}\n")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="sw-factory", description="Command-line tools for the BSRI software factory.")
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    commands = parser.add_subparsers(dest="command", metavar="<command>")

    session_cli.add_commands(commands)
    coordination_cli.add_commands(commands)
    assessment_cli.add_commands(commands)
    efficiency = commands.add_parser("efficiency", help="select tests or consolidate a group's review findings")
    operations = efficiency.add_subparsers(dest="operation", required=True)
    selection = operations.add_parser("plan", help="print a read-only test selection for one group")
    selection.add_argument("id")
    selection.add_argument("--input", required=True, type=Path, metavar="FILE")
    findings = operations.add_parser("findings", help="group raw review reports without changing verdicts")
    findings.add_argument("sources", nargs="+", metavar="LENS=FILE")
    for operation in (selection, findings):
        operation.add_argument("--project", type=Path)
        operation.set_defaults(handler=_cmd_efficiency)

    config = commands.add_parser("config", help="inspect and validate factory configuration")
    config_commands = config.add_subparsers(dest="config_command", metavar="<subcommand>")
    check = config_commands.add_parser(
        "check",
        help="validate roles.yaml and skills.yaml, and a project's sw-factory.yaml; exit 1 listing every problem",
    )
    check.add_argument(
        "--project",
        type=Path,
        metavar="PATH",
        help="a project folder or sw-factory.yaml to validate as well (its role overrides are applied)",
    )
    check.set_defaults(handler=_cmd_config_check)

    role = commands.add_parser("role", help="resolve a role to a model and run it headless")
    role.set_defaults(handler=_cmd_role_help, role_parser=role)
    role_commands = role.add_subparsers(dest="role_command", metavar="<subcommand>")
    resolve = role_commands.add_parser(
        "resolve",
        help="print the role's vendor, model and effort, and how it runs on the host, as JSON",
    )
    run = role_commands.add_parser(
        "run",
        help="run a headless role: prompt file in, review file out (exit 0 done, 1 failed, 3 not a command)",
    )
    evidence = role_commands.add_parser("evidence", help="record a host-managed review attempt")
    evidence.set_defaults(handler=session_cli.native_evidence)
    evidence.add_argument("id")
    evidence.add_argument("--assignment", required=True)
    evidence.add_argument("--phase", required=True, choices=("start", "finish"))
    evidence.add_argument("--session", required=True)
    evidence.add_argument("--failed", action="store_true", help="close a failed host attempt without a reply")
    evidence.add_argument("--replace-stopped-command", metavar="TOKEN",
                          help="original lead only, report mode with ownership off. Confirm the reviewer command "
                          "has stopped and retry --phase start with the same token and separate reviewer session. "
                          "Never stops a process. Excludes testers, native attempts and --failed.")
    evidence.add_argument("--metadata", type=Path)
    evidence.add_argument("--reply", type=Path, help="external native tester reply on finish")
    evidence.add_argument("--project", type=Path)
    preview = role_commands.add_parser("preview", help="show a proposed team without running it")
    preview.add_argument("--host", required=True, choices=get_args(Vendor))
    preview.add_argument("--author", required=True, choices=get_args(Vendor))
    preview.add_argument("--track", required=True, choices=TRACK_PREFIX)
    preview.add_argument("--round", required=True, type=int)
    preview.add_argument("--project", type=Path)
    preview.set_defaults(handler=_cmd_preview)
    for sub in (resolve, run):
        sub.add_argument("--decision", help="owner decision identifying the author")
        sub.add_argument("--item", help="work ID for an orchestration profile")
        sub.add_argument("--artifact", help="task ID, spec or plan")
        sub.add_argument("role", metavar="ROLE", help="a role name from roles.yaml")
        sub.add_argument("--host", required=True, choices=get_args(Vendor), help="the vendor of the session")
        sub.add_argument(
            "--author",
            choices=get_args(Vendor),
            help="the vendor that wrote the work under review (default: the host's)",
        )
        sub.add_argument("--fallback", action="store_true", help="use the role's fallback binding")
        sub.add_argument(
            "--project",
            type=Path,
            metavar="PATH",
            help="a project folder or sw-factory.yaml whose role overrides are applied",
        )
    run.add_argument("--prompt", required=True, type=Path, metavar="FILE", help="the prompt, sent on stdin")
    freeze = role_commands.add_parser("freeze", help="save the review team before dispatch")
    freeze.set_defaults(handler=_cmd_freeze)
    freeze.add_argument("--host", required=True, choices=get_args(Vendor), help="vendor of the lead")
    freeze.add_argument("--author", choices=get_args(Vendor), help="vendor of the original author")
    freeze.add_argument("--project", type=Path, help="project path")
    freeze.add_argument("--item", required=True, help="work item ID")
    freeze.add_argument("--artifact", required=True, help="task ID or document type")
    for sub in (freeze, run):
        sub.add_argument("--round", type=int, required=sub is freeze, metavar="N", help="the frozen review round")
        if sub is freeze:
            sub.add_argument("--decision")
        sub.add_argument("--revision", help="spec or plan revision such as 2 or 2.10 (no leading zeros)")
        sub.add_argument("--surface", action="store_true", help="include surface-dependent categories")
        sub.add_argument("--last-task", action="store_true", help="run last-task reviews")
        sub.add_argument("--fresh", action="store_true", help="do not carry earlier category passes")
        sub.add_argument("--start", metavar="COMMIT", help="start for line-count rules")
    run.add_argument("--attempt", type=int, help="positive tester report number")
    run.add_argument("--reviewer", default="primary", metavar="ID", help="reviewer ID (default primary)")
    run.add_argument("--out", required=True, type=Path, metavar="FILE", help="where the reviewer's text is written")
    run.add_argument("--schema", type=Path, metavar="FILE", help="a JSON schema for the reply (Codex only)")
    resolve.set_defaults(handler=_cmd_role_resolve)
    run.set_defaults(handler=_cmd_role_run)

    panel = commands.add_parser("panel", help="combine the lens reviews of a task round into one verdict")
    panel.set_defaults(handler=_cmd_panel_help, panel_parser=panel)
    panel_commands = panel.add_subparsers(dest="panel_command", metavar="<subcommand>")
    combine_cmd = panel_commands.add_parser(
        "combine",
        help="read the round's lens reviews, write the panel summary (exit 0 PASS, 1 CHANGES, 2 INCOMPLETE)",
    )
    combine_cmd.add_argument(
        "work_dir",
        type=Path,
        metavar="WORK_DIR",
        help="the work item's folder, sw-factory/work/<ID>-<slug>; its name gives the track, and its lenses come "
        "from the project's REVIEW.md",
    )
    subject = combine_cmd.add_mutually_exclusive_group(required=True)
    subject.add_argument("--document", choices=("spec", "plan"), help="combine an opted-in document panel")
    combine_cmd.add_argument("--revision", help="the reviewed document revision such as 2 or 2.10 (no leading zeros)")
    subject.add_argument("--task", metavar="T", help="the task id, as in reviews/<T>-r<N>-<lens>.md")
    combine_cmd.add_argument("--round", required=True, type=int, metavar="N", help="the review round, 1 or more")
    combine_cmd.add_argument(
        "--commit",
        metavar="SHA",
        help="the commit that was reviewed (default: HEAD of the project, as a full SHA)",
    )
    combine_cmd.add_argument(
        "--fresh", action="store_true", help="every lens must report (a merge-gate re-review); no earlier pass carries"
    )
    combine_cmd.set_defaults(handler=_cmd_panel_combine)
    lenses_cmd = panel_commands.add_parser(
        "lenses",
        help="print the lenses that review this round, one per line (from round 2 a lens whose earlier review passed "
        "is carried, not run)",
    )
    lenses_cmd.add_argument("work_dir", type=Path, metavar="WORK_DIR", help="the work item's folder, as for combine")
    lenses_cmd.add_argument("--task", required=True, metavar="T", help="the task id")
    lenses_cmd.add_argument("--round", required=True, type=int, metavar="N", help="the review round, 1 or more")
    lenses_cmd.add_argument("--fresh", action="store_true", help="every lens (a merge-gate re-review)")
    for sub in (combine_cmd, lenses_cmd):  # REVIEW.md's when rules (F26): pass the same to both commands
        sub.add_argument(
            "--surface",
            action="store_true",
            help="the task touches a security surface (a network surface, authentication, secrets, input from outside "
            "the program, containers or deployment charts): runs a lens whose when rule is 'surface'",
        )
        sub.add_argument(
            "--last-task",
            action="store_true",
            help="this is the item's last task (in an Epic, the milestone's last task): runs a lens whose when rule is "
            "'last-task', over the whole item's (milestone's) change",
        )
        sub.add_argument(
            "--start",
            metavar="SHA",
            help="the commit the task's change starts from, for a lens whose when rule is 'code-lines>N'",
        )
    lenses_cmd.set_defaults(handler=_cmd_panel_lenses)

    work = commands.add_parser("work", help="open work items and read or update their Status line")
    work.set_defaults(handler=_cmd_work_help, work_parser=work)
    work_commands = work.add_subparsers(dest="work_command", metavar="<subcommand>")
    new = work_commands.add_parser(
        "new",
        help="open a work item: allocate its id, branch, folder of template files and first commit; prints JSON",
    )
    new.add_argument("--track", required=True, choices=sorted(TRACK_PREFIX), help="the track the work belongs to")
    new.add_argument("--slug", required=True, metavar="S", help="short name for the branch and folder: a-z, 0-9 and -, up to 40")
    new.add_argument("--title", required=True, metavar="T", help="one line saying what the work is")
    new.set_defaults(handler=_cmd_work_new)
    status = work_commands.add_parser("status", help="print the Status line of a work item's progress.md, as JSON")
    set_status = work_commands.add_parser(
        "set-status",
        help="rewrite the Status line and log a note at the top of ## Log, then print the new Status as JSON "
        "(does not commit)",
    )
    for sub in (status, set_status):
        sub.add_argument("id", metavar="ID", help="the work id, such as FIX-3; its folder must be in the checked-out tree")
    set_status.add_argument("--stage", required=True, metavar="S", help="the stage, such as build")
    set_status.add_argument("--state", required=True, metavar="S", help="the state within the stage, such as 'in progress'")
    set_status.add_argument("--next", required=True, metavar="TEXT", help="what the next session should do")
    set_status.add_argument("--note", required=True, metavar="TEXT", help="the log entry")
    status.set_defaults(handler=_cmd_work_status)
    set_status.set_defaults(handler=_cmd_work_set_status)
    for sub in (new, status, set_status):
        sub.add_argument(
            "--project",
            type=Path,
            metavar="PATH",
            help="a project folder or sw-factory.yaml (default: the project around the current folder)",
        )
    target = commands.add_parser(
        "target",
        help="switch a work item's product repos to its branch in place, check them, finish them and list changes "
        "(never commits, pushes, stashes or discards in a target)",
    )
    target.set_defaults(handler=_cmd_target_help, target_parser=target)
    target_commands = target.add_subparsers(dest="target_command", metavar="<subcommand>")
    t_start = target_commands.add_parser(
        "start", help="switch the target to the item's branch (cut from its base when new) and record it; prints JSON"
    )
    t_check = target_commands.add_parser(
        "check",
        help="check each target is on the item's branch; prints JSON (exit 0 when all are, else 1)",
    )
    t_finish = target_commands.add_parser("finish", help="switch the target back to its base branch; prints JSON")
    t_diff = target_commands.add_parser("diff", help="print each target's diff from its starting commit to HEAD")
    t_list = target_commands.add_parser("list", help="the item's targets and their HEAD commits, as JSON")
    for sub in (t_start, t_check, t_finish, t_diff, t_list):
        sub.add_argument("id", metavar="ID", help="the work id, such as FIX-3; its folder must be in the checked-out tree")
        sub.add_argument(
            "--project",
            type=Path,
            metavar="PATH",
            help="a project folder or sw-factory.yaml (default: the project around the current folder)",
        )
    for sub in (t_start, t_finish):
        sub.add_argument("path", metavar="PATH", help="the target's folder relative to the product root ('.' for the root repo)")
    t_check.add_argument("path", nargs="?", metavar="PATH", help="one target (default: all of the item's targets)")
    t_start.add_argument("--allow-dirty", action="store_true", help="carry tracked changes over to the item's branch")
    t_check.add_argument("--fix", action="store_true", help="switch a target that left the branch back to it (never off another item's branch)")
    t_finish.add_argument("--delete-branch", action="store_true", help="delete the item's local branch if it is merged")
    t_start.set_defaults(handler=_cmd_target_start)
    t_check.set_defaults(handler=_cmd_target_check)
    t_finish.set_defaults(handler=_cmd_target_finish)
    t_diff.set_defaults(handler=_cmd_target_diff)
    t_list.set_defaults(handler=_cmd_target_list)
    approve = commands.add_parser(
        "approve",
        help="record the owner's approval of a work item's artifact from their chat message; prints the "
        "record's path as JSON (does not commit; exit 1 if refused)",
    )
    approve.add_argument("id", metavar="ID", help="the work id, such as FEA-12; its folder must be in the checked-out tree")
    approve.add_argument("artifact", metavar="ARTIFACT", help="what was approved, such as spec or plan: a-z, 0-9 and -")
    approve.add_argument("--accept-unresolved", metavar="DECISION", help=EXCEPTION_HELP)
    approve.add_argument("--rev", required=True, metavar="R", help="revision in digits and dots. For orchestrated documents use 2 or 2.10 (no leading zeros)")
    quote_source = approve.add_mutually_exclusive_group(required=True)
    quote_source.add_argument(
        "--quote",
        metavar="Q",
        help="the owner's message, word for word (write --quote=TEXT if it could start with a dash; "
        "for words with quotes, $, %% or line breaks prefer --quote-file)",
    )
    quote_source.add_argument(
        "--quote-file",
        type=Path,
        metavar="PATH",
        help="a UTF-8 file holding the owner's message, word for word; read exactly as --quote would be, "
        "and safe from shell quoting",
    )
    approve.add_argument("--approver", required=True, metavar="A", help="who approved; must be listed under approvers in sw-factory.yaml")
    approve.add_argument("--commit", required=True, metavar="C", help="the commit that holds the approved revision")
    approve.add_argument("--host", default="", metavar="H", help="the host of the session, such as claude or codex")
    approve.add_argument("--session", default="", metavar="S", help="the session id, if the host has one")
    approve.add_argument(
        "--project",
        type=Path,
        metavar="PATH",
        help="a project folder or sw-factory.yaml (default: the project around the current folder)",
    )
    approve.set_defaults(handler=_cmd_approve)
    gate = commands.add_parser(
        "gate",
        help="run the merge gate on a work item and write merge-gate.md in its folder; prints the report's path "
        "and GATE: PASS or GATE: FAIL (exit 0 PASS, 1 FAIL, 2 could not run)",
    )
    gate.add_argument("id", metavar="ID", help="the work id, such as FEA-12; its folder must be in the checked-out tree")
    gate.add_argument(
        "--spot-check",
        required=True,
        metavar="TEXT",
        help="the acceptance criterion you checked by hand and what you saw (write --spot-check=TEXT if it could "
        "start with a dash); empty text fails the gate",
    )
    gate.add_argument(
        "--reviewed-commit",
        metavar="SHA",
        help="with orchestration, must match the latest task and round, even if an earlier panel passed. "
        "Otherwise defaults to the newest passing panel or final round with a disposition.",
    )
    gate.add_argument("--accept-unresolved", metavar="DECISION", help=EXCEPTION_HELP)
    gate.add_argument("--milestone", type=int, metavar="N",
                      help="capture failed Epic milestone verification as gate-mN (default final gate)")
    gate.add_argument("--reuse-full", action="store_true",
                      help="reuse a matching full run with efficiency.environment configured, else run fresh")
    gate.add_argument("--no-verify", action="store_true", help="skip the full verify command (reported as skipped)")
    gate.add_argument(
        "--verified-by",
        metavar="REPORT",
        help="a committed report of an earlier full verify run that passed (a tester's or demo report, a verify note "
        "or a merge-gate.md): with --verified-at, the gate checks it and cites it instead of running the command "
        "again, when only documents changed since",
    )
    gate.add_argument(
        "--verified-at",
        metavar="SHA",
        help="the commit the run cited by --verified-by tested; in the beside layout, <path>@<sha>, ... naming every "
        "target",
    )
    gate.add_argument(
        "--builds-approved",
        action="store_true",
        help="the owner agreed to the full build (needed when sw-factory.yaml says builds: ask)",
    )
    gate.add_argument(
        "--project",
        type=Path,
        metavar="PATH",
        help="a project folder or sw-factory.yaml (default: the project around the current folder)",
    )
    gate.set_defaults(handler=_cmd_gate)

    setup = commands.add_parser(
        "setup",
        help="set up the project in the current folder for the factory: sw-factory.yaml, REVIEW.md, TAILORING.md, the "
        "sw-factory/ folders and a factory section in CLAUDE.md/AGENTS.md (or, with --layout beside, all of them in "
        "a git repo of their own and one line in the product's local exclude file); prints what it created and "
        "updated, and the project rules that conflict with factory defaults, as JSON (does not commit in the product; "
        "exit 2 if it refuses)",
    )
    setup.add_argument("--project", required=True, metavar="NAME", help="the project's name, as shown in reports")
    setup.add_argument(
        "--verify-quick",
        required=True,
        metavar="CMD",
        help="the verify command for one task: builds and tests what the task touched",
    )
    setup.add_argument(
        "--verify-full",
        required=True,
        metavar="CMD",
        help="the verify command for the whole build and test suite",
    )
    setup.add_argument(
        "--approver",
        required=True,
        action="append",
        metavar="NAME",
        help="who may approve a checkpoint in chat; repeat for more than one",
    )
    setup.add_argument(
        "--base",
        default=SetupAnswers.base_branch,
        metavar="B",
        help="the branch finished work merges into (default: %(default)s)",
    )
    setup.add_argument(
        "--branching",
        choices=BRANCHING,
        default=SetupAnswers.branching,
        help="one branch per work item, or all work on one branch (default: %(default)s)",
    )
    setup.add_argument(
        "--work-branch",
        metavar="B",
        help="the one branch all work goes on; used only with --branching single",
    )
    setup.add_argument(
        "--builds",
        choices=BUILDS,
        default=SetupAnswers.builds,
        help="allow the full build, or ask the owner before each run (default: %(default)s)",
    )
    setup.add_argument(
        "--mode",
        choices=MODES,
        default=SetupAnswers.mode,
        help="stop at each checkpoint for approval, or carry on (default: %(default)s)",
    )
    setup.add_argument(
        "--layout",
        choices=LAYOUTS,
        default=SetupAnswers.layout,
        help="keep the factory's files in the project (in-repo), or in a git repo of their own that the product never "
        "tracks (beside) (default: %(default)s)",
    )
    setup.add_argument(
        "--records",
        default=SetupAnswers.records,
        metavar="PATH",
        help="with --layout beside: the records folder, relative to the current folder (default: %(default)s)",
    )
    setup.set_defaults(handler=_cmd_setup)

    skills = commands.add_parser(
        "skills", help="check that the third-party skills the roles need are installed, and find where one is"
    )
    skills.set_defaults(handler=_cmd_skills_help, skills_parser=skills)
    skills_commands = skills.add_subparsers(dest="skills_command", metavar="<subcommand>")
    skills_check = skills_commands.add_parser(
        "check",
        help="list the required skills that are present or missing on a host, with the fallback for each missing "
        "one, and the interactive skills bound to unattended roles (exit 0 ready, 1 not ready, 2 could not run)",
    )
    skills_check.add_argument("--host", required=True, choices=get_args(SkillHost), help="the host whose skills to check")
    skills_check.add_argument(
        "--project",
        type=Path,
        metavar="PATH",
        help="a project folder or sw-factory.yaml: its own skill folders are searched and its role overrides applied",
    )
    skills_check.add_argument(
        "--home",
        type=Path,
        metavar="PATH",
        help="the home folder that holds the host's skill folders (default: the user's home)",
    )
    skills_check.set_defaults(handler=_cmd_skills_check)
    skills_path = skills_commands.add_parser(
        "path",
        help="print the absolute path of an installed skill's SKILL.md, found where the host loads skills from "
        "(exit 0 found; 1 not installed, printing 'none'; 2 could not run)",
    )
    skills_path.add_argument("name", metavar="NAME", help="the skill's name, such as codebase-design")
    skills_path.add_argument(
        "--host", required=True, choices=get_args(SkillHost), help="the app whose skill folders to search"
    )
    skills_path.add_argument(
        "--project",
        type=Path,
        metavar="PATH",
        help="a project folder or sw-factory.yaml: its own skill folders are searched too",
    )
    skills_path.add_argument(
        "--home",
        type=Path,
        metavar="PATH",
        help="the home folder that holds the host's skill folders (default: the user's home)",
    )
    skills_path.set_defaults(handler=_cmd_skills_path)

    prompt = commands.add_parser("prompt", help="fill in the prompt templates the factory's roles read")
    prompt.set_defaults(handler=_cmd_prompt_help, prompt_parser=prompt)
    prompt_commands = prompt.add_subparsers(dest="prompt_command", metavar="<subcommand>")
    render_cmd = prompt_commands.add_parser(
        "render",
        help="fill every {{name}} placeholder of a template and write the prompt to --out (exit 2, listing every "
        "placeholder without a value, if any is missing)",
    )
    render_cmd.add_argument(
        "template",
        type=Path,
        metavar="TEMPLATE",
        help="the template, such as prompts/lens-security.md; a relative path that does not exist from the current "
        "folder is taken from the factory checkout",
    )
    render_cmd.add_argument(
        "--set",
        action="append",
        default=[],
        metavar="NAME=VALUE",
        help="the value of the placeholder {{NAME}}; repeat for each placeholder",
    )
    render_cmd.add_argument(
        "--from-review-md",
        type=Path,
        metavar="PATH",
        help="a project's REVIEW.md: fills lens, checklist (that lens's section) and nit_cap for a lens prompt; "
        "needs --lens",
    )
    render_cmd.add_argument("--lens", metavar="L", help="the lens whose checklist --from-review-md fills in")
    render_cmd.add_argument(
        "--reference-skill",
        metavar="NAME",
        help="fill {{reference_skill}} with the installed skill NAME, registered for the lens in config/skills.yaml: "
        "its SKILL.md and listed files, or its fallback's SKILL.md, or a sentence that none was available ('none' "
        "gives that sentence). Needs --lens and --host",
    )
    render_cmd.add_argument(
        "--host",
        choices=get_args(SkillHost),
        help="the app (not the vendor) whose user-level skill folders --reference-skill searches; a project's own "
        "skill folders are never searched",
    )
    render_cmd.add_argument(
        "--home",
        type=Path,
        metavar="PATH",
        help="the home folder that holds the host's skill folders (default: the user's home)",
    )
    render_cmd.add_argument(
        "--full-review",
        action="store_true",
        help="the round reviews the whole change whatever its number (a merge-gate re-review): fills {{round_type}} "
        "as a full review; without it, rounds after the second are confirmation rounds",
    )
    render_cmd.add_argument("--out", required=True, type=Path, metavar="FILE", help="where the prompt is written (UTF-8)")
    render_cmd.set_defaults(handler=_cmd_prompt_render)
    return parser


def _dispatch(args, handler):
    if handler == _cmd_prompt_render:
        session_cli.observer_output(args)
    if handler == _cmd_role_run:
        coordination_cli.check_staging(args.out)
    if (handler in (_cmd_work_set_status, _cmd_approve, _cmd_target_start, _cmd_target_finish,
                    _cmd_role_run, _cmd_freeze, _cmd_panel_combine, _cmd_gate, session_cli.native_evidence) or (handler == _cmd_target_check and args.fix)):
        project = args.work_dir if handler == _cmd_panel_combine else args.project
        try:
            paths = project_from_option(project)
        except FileNotFoundError:
            return handler(args)
        from swfactory.config import _read_yaml
        raw = _read_yaml(paths.records / PROJECT_CONFIG)
        if isinstance(raw, dict) and "coordination" in raw and "orchestration" not in raw:
            cfg = load_project_config(paths.records / PROJECT_CONFIG)
            # Custom launchers stage their own read-only model outputs outside
            # the checkout. No factory profile or assignment is inferred here.
            if handler == _cmd_role_run:
                if (args.out.resolve().is_relative_to(paths.records)
                        or args.out.resolve().is_relative_to(paths.root)):
                    raise Refused("stage custom reviewer output outside the project")
                args.coordinated_role = True
                if not args.item:
                    return handler(args)
                args.id, args.item = args.item, None
            if handler in (_cmd_freeze, session_cli.native_evidence):
                raise Refused("assignment dispatch requires orchestration")
            name = args.work_dir.resolve().name if handler == _cmd_panel_combine else args.id
            item = find_work_item(paths.records, name)
            if handler == _cmd_panel_combine and args.work_dir.resolve() != item.path.resolve():
                raise Refused("expected the item folder")
            shared = coordination_cli.registry(paths, cfg, item)
            args.check_claim = lambda: shared.check(item.id, os.getenv("SW_FACTORY_RUN"))
            args.check_claim()
        if isinstance(raw, dict) and "orchestration" in raw:
            cfg = load_project_config(paths.records / PROJECT_CONFIG)
            if handler == session_cli.native_evidence and args.replace_stopped_command is not None:
                if ":tester:" in args.assignment:
                    raise Refused("cannot replace a tester command")
                if (args.phase != "start" or args.failed or args.reply or cfg.orchestration["ownership"]
                        or cfg.orchestration["verification"] != "report"):
                    raise Refused("replacement requires a reviewer start in report mode with ownership off")
            if handler == _cmd_panel_combine:
                name = args.work_dir.resolve().name
            elif handler in (_cmd_role_run, _cmd_freeze):
                if not args.item:
                    raise ValueError("supply --item for dispatch")
                name = args.item
            else:
                name = args.id
            item = find_work_item(paths.records, name)
            if handler == _cmd_panel_combine and args.work_dir.resolve() != item.path.resolve():
                raise Refused("expected the item folder")
            session = session_cli.checked_session(paths, item) if cfg.orchestration["ownership"] else None
            if not session:
                session_cli.check_unowned(cfg, args)
            if cfg.orchestration["verification"] == "required":
                raise Refused("cannot verify this lead directly")
            if handler in (_cmd_freeze, _cmd_role_run):
                if session:
                    session.check()
                if not args.artifact or not args.round:
                    raise ValueError("supply --artifact and --round for dispatch")
                if handler == _cmd_role_run and args.role == "tester":
                    from swfactory.tester_dispatch import run_tester
                    return run_tester(args, paths, item, session, run_invocation, _sandbox_check(paths.records))
                if handler == _cmd_role_run and args.attempt is not None:
                    raise ValueError("--attempt is only for tester reports")
                row = assignments.latest(item.path, args.artifact)
                if handler == _cmd_freeze or not row or args.round > row["round"]:
                    with session.mutation() if session else contextlib.nullcontext() as lead:
                        if lead and assignments.APPS[args.host] != lead["host"]:
                            raise Refused("the host must match the originating lead")
                        try:
                            row = _freeze(args, item, cfg)
                        except (FileExistsError, ValueError):
                            # A concurrent first dispatch may have won the atomic create.
                            # Never replace that round or silently accept a decision.
                            row = assignments.latest(item.path, args.artifact)
                            if (handler == _cmd_freeze or args.decision or not row
                                    or row["round"] != args.round):
                                raise
                        else:
                            session_cli.record_lead(paths, item, args, session, "freeze")
                    if handler == _cmd_freeze:
                        print(json.dumps(row, indent=2))
                        return 0
                elif args.decision:
                    raise ValueError("--decision requires a new round")
                if ((args.fresh and not row["fresh"]) or any(
                        getattr(args, key) and getattr(args, key) != row.get("rules", {}).get(key)
                        for key in ("surface", "last_task", "start"))):
                    raise ValueError("review flags conflict with the frozen round")
                return session_cli.role_run(args, paths, item, session, handler)
            if handler == _cmd_gate:
                return session_cli.gate(args, paths, item, session, handler)
            native = args.assignment if handler == session_cli.native_evidence else None
            with session.mutation(native=native) if session else contextlib.nullcontext() as lead:
                if handler == session_cli.native_evidence:
                    return session_cli.native_evidence(args, paths, item, lead)
                session_cli.record_lead(paths, item, args, session, handler.__name__.removeprefix("_cmd_"))
                return handler(args)
    return handler(args)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(__version__)
        return 0
    handler = getattr(args, "handler", None)
    if handler is None:
        parser.print_help()
        return 2
    with sigterm_as_system_exit():
        try:
            return _dispatch(args, handler)
        except Refused as err:
            print(err, file=sys.stderr)
            return 1
        except ConfigError as err:
            return _print_problems(err.problems)
        except (ValueError, OSError, GitError) as err:
            return _print_problems([str(err)])


if __name__ == "__main__":
    raise SystemExit(main())
