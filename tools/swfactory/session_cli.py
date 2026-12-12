"""Command-line session actions and shared checks for enabled projects."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

from swfactory.config import PROJECT_CONFIG, load_project_config
from swfactory.gitutil import GitError, current_branch, ref_exists, run_git
from swfactory.locate import find_project
from swfactory.sessions import HOSTS, Refused, Session
from swfactory.targets import target_folder, target_heads
from swfactory.workitems import find_work_item


def add_commands(commands):
    session = commands.add_parser("session", help="manage the lead of an item")
    actions = session.add_subparsers(dest="action", required=True)
    for name in ("status", "acquire", "check", "release", "recover"):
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
    session = Session(paths.records, item.id)

    def snapshot():
        try:
            return _snapshot(paths, item)
        except (ValueError, GitError, OSError) as exc:
            if args.action != "recover":
                raise
            return {"error": str(exc)}

    if args.action == "status":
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
