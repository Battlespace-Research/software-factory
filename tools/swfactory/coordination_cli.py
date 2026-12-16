"""Public registry operations and the bridge for projects with their own launcher."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
import uuid

from swfactory.config import PROJECT_CONFIG, load_project_config
from swfactory.coordination import Registry
from swfactory.locate import find_project
from swfactory.sessions import Refused
from swfactory.tracks import TRACK_PREFIX
from swfactory.workitems import BRANCH_PREFIX, find_work_item, next_id


def add_options(action):
    action.add_argument("--machine", default=os.getenv("SW_FACTORY_MACHINE"),
                        help="public machine alias (or SW_FACTORY_MACHINE)")
    action.add_argument("--resource", action="append", default=[], help="exclusive shared label, repeatable")


def add_commands(commands):
    group = commands.add_parser("coordination", help="coordinate independent clones over a Git remote")
    actions = group.add_subparsers(dest="action", required=True)
    for name in ("init", "status", "acquire", "check", "release", "recover"):
        action = actions.add_parser(name)
        action.add_argument("--project", type=Path)
        if name not in ("init", "status"):
            action.add_argument("id")
        if name == "acquire":
            add_options(action)
            action.add_argument("--also", action="append", default=[], help="another ID on the same branch")
        if name == "recover":
            action.add_argument("--expected-claim", required=True)
            action.add_argument("--owner-confirmed", action="store_true")
            action.add_argument("--drained", action="store_true")
        action.set_defaults(handler=command)


def registry(paths, cfg, item=None):
    if cfg.coordination_remote:
        # Beside projects switch each target from base to the item's branch and
        # back under the claim. Reserve that destination before the first switch.
        branch = None
        if item and paths.layout == "beside":
            branch = cfg.branch_prefix + item.id + "-" + item.slug
        return Registry(paths.records, cfg.coordination_remote, target_branch=branch)
    return None


def check_staging(output):
    """Do not let an unrelated --project write directly into coordinated records."""
    from swfactory.config import _read_yaml
    try:
        destination = find_project(output.resolve().parent)
    except FileNotFoundError:
        return
    raw = _read_yaml(destination.records / PROJECT_CONFIG)
    if isinstance(raw, dict) and "coordination" in raw and "orchestration" not in raw:
        raise Refused("stage custom reviewer output outside the project")


def command(args):
    start = args.project or Path.cwd()
    paths = find_project(start.parent if start.is_file() else start)
    cfg = load_project_config(paths.records / PROJECT_CONFIG)
    item = None
    if paths.layout == "beside" and args.action in ("acquire", "check"):
        item = find_work_item(paths.records, args.id)
    remote = registry(paths, cfg, item)
    if remote is None:
        raise Refused("configure coordination.remote in sw-factory.yaml first")
    if args.action == "init":
        numbers = {prefix: int(next_id(paths.records, track, cfg.base_branch).split("-")[1]) - 1
                   for track, prefix in TRACK_PREFIX.items()}
        prefixes = {BRANCH_PREFIX, cfg.branch_prefix}
        for name in remote.existing_items({cfg.base_branch, cfg.work_branch}, prefixes):
            match = re.fullmatch(r"(FIX|FEA|EPIC)-([0-9]+)[a-z]?(?:-.+)?", name)
            if match:
                numbers[match[1]] = max(numbers[match[1]], int(match[2]))
        result = remote.initialize(numbers)
    elif args.action == "status":
        result = remote.status()
    elif args.action == "recover":
        result = remote.recover(args.id, args.expected_claim, confirmed=args.owner_confirmed,
                                drained=args.drained)
    elif (cfg.orchestration or {}).get("ownership"):
        raise Refused("use session acquire, check and release with orchestration ownership")
    elif args.action == "acquire":
        run = uuid.uuid4().hex
        if paths.layout == "beside" and args.also:
            raise Refused("beside targets require individual branch claims")
        claim = remote.acquire(args.id, args.machine, args.resource, run, also=args.also)
        result = dict(run=run, claim=claim)
    elif args.action == "check":
        result = remote.check(args.id, os.getenv("SW_FACTORY_RUN"))
    else:
        result = remote.release(args.id, os.getenv("SW_FACTORY_RUN"))
    print(json.dumps(result, indent=2))
    return 0
