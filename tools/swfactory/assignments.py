"""Immutable team assignments. A change of host does not change the review policy."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from pathlib import Path

from swfactory.config import APPS, ProjectConfig, profile_peers, profile_table
from swfactory.document_revision import parse_revision
from swfactory.gitutil import ref_exists, run_git
from swfactory.locate import find_project
from swfactory.roles import ResolvedRole, resolve_role
from swfactory.targets import read_targets, resolve_target_path, target_folder


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def artifact_dir(work: Path, artifact: str) -> Path:
    if not re.fullmatch(r"(?:spec|plan|(?:M[1-9][0-9]*-)?T[1-9][0-9]*[a-z]?)", artifact):
        raise ValueError("expected spec, plan or a task ID")
    path = work / "assignments" / artifact
    if not path.resolve().is_relative_to(work.resolve()):
        raise ValueError("assignment outside work folder")
    return path


def _assignment_path(work: Path, artifact: str, number: int) -> Path:
    return artifact_dir(work, artifact) / ("implementation.json" if number == 0 else f"r{number}.json")


def _create_assignment(work: Path, row: dict) -> Path:
    path = _assignment_path(work, row["artifact"], row["round"])
    path.parent.mkdir(parents=True, exist_ok=True)
    stream = tempfile.NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False)
    try:
        with stream:
            json.dump(row, stream, sort_keys=True, indent=2)
        os.link(stream.name, path)
    finally:
        Path(stream.name).unlink(missing_ok=True)
    return path


def save_implementation(work: Path, row: dict) -> Path:
    """Repeated requests must identify the same implementation."""
    if row["round"] != 0 or row["item"] != work.name:
        raise ValueError("expected this item's implementation assignment")
    artifact = row["artifact"]
    path = _assignment_path(work, artifact, 0)
    if not path.exists():
        if latest(work, artifact):
            raise ValueError("review has already started")
        try:
            return _create_assignment(work, row)
        except FileExistsError:
            pass
    if read_round(work, artifact, 0) != row:
        raise ValueError("implementation assignment changed")
    return path


def read_round(work: Path, artifact: str, number: int) -> dict:
    path = _assignment_path(work, artifact, number)
    row = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(row, dict) or row.get("version") != 1 or row.get("artifact") != artifact
            or row.get("round") != number or row.get("item") != work.name
            or row.get("digest") != digest({k: v for k, v in row.items() if k != "digest"})):
        raise ValueError(f"invalid assignment {path.name}")
    return row


def latest(work: Path, artifact: str) -> dict | None:
    files = artifact_dir(work, artifact).glob("r*.json")
    number = max((int(p.stem[1:]) for p in files if re.fullmatch(r"r[1-9][0-9]*", p.stem)), default=0)
    return read_round(work, artifact, number) if number else None


def active_assignment(work: Path, artifact: str) -> dict | None:
    """The latest review or, before round one, a saved implementation with no panel votes."""
    row = latest(work, artifact)
    if row is None and _assignment_path(work, artifact, 0).exists():
        return read_round(work, artifact, 0)
    return row


def team(cfg: ProjectConfig, host: str, author: str) -> dict:
    """Resolve all potential roles once. Round selection is a separate operation."""
    table = profile_table(cfg, host)
    roles = {}
    for name in table.roles:
        primary = resolve_role(table, name, host, author)
        roles[name] = {"resolved": asdict(primary),
                       "fallback": asdict(resolve_role(table, name, host, author, True)),
                       "peers": profile_peers(cfg, host, name)}
    return {"origin": host, "roles": roles, "verification": cfg.orchestration.get("verification", "off")}


def members(policy: dict, name: str) -> list[dict]:
    if name not in policy["roles"]:
        raise ValueError(f"unknown role {name}")
    entry = policy["roles"][name]
    r = entry["resolved"]
    primary = dict(id="primary", provider=r["vendor"], model=r["model"], effort=r["effort"], rounds="all")
    for peer in entry["peers"]:
        if (peer["provider"], peer["model"]) == (primary["provider"], primary["model"]):
            raise ValueError(f"{name}: reviewer {peer['id']} duplicates the primary")
    return [primary, *entry["peers"]]


def _decision(work: Path, cfg: ProjectConfig, ref: str, *, active=False) -> dict:
    """A recorded policy change is explicit and names its approver and reason."""
    if not re.fullmatch(r"D[0-9]+", ref):
        raise ValueError("expected a decision ID")
    lines = (work / "decisions.md").read_text(encoding="utf-8").splitlines()
    rows = [line.split("|") for line in lines if re.match(rf"^\|\s*{ref}\s*\|", line)]
    if len(rows) != 1 or len(rows[0]) < 6:
        raise ValueError(f"missing or ambiguous decision {ref}")
    if active:
        index = lines.index("|".join(rows[0]))
        for line in lines[index + 1:]:
            cells = line.split("|")
            if len(cells) >= 6 and re.fullmatch(r"D[0-9]+", cells[1].strip()):
                if ref in (v.strip() for v in cells[5].split(",")):
                    raise ValueError(f"{ref}: decision superseded by {cells[1].strip()}")
    decision, reason = (s.strip() for s in rows[0][3:5])
    approvers = [a for a in cfg.approvers if decision.startswith(a + ":")]
    if not reason or not approvers:
        raise ValueError(f"{ref}: name an approver followed by ':' and give a reason")
    result = dict(id=ref, approver=approvers[0], reason=reason, decision=decision)
    if active:
        result["row"] = rows[0]
    return result


def recover_author(work: Path, cfg: ProjectConfig, artifact: str, *,
                   current_log: Path | None = None) -> tuple[str | None, bool]:
    """Return the vendor and whether evidence of earlier work needs an owner decision."""
    saved = active_assignment(work, artifact)
    if saved:
        return saved["author"], False
    docs = artifact in ("spec", "plan")
    role = "author" if docs else "implementer"
    item = work.name.split("-", 2)
    tag = "-".join(item[:2]) + ("" if docs else "/" + artifact)
    current = current_log.resolve() if current_log else None
    old = any(p.resolve() != current and not re.fullmatch(rf"{artifact}-quick-[0-9]+\.log", p.name)
              for p in (work / "reviews").glob(f"{artifact}-*"))
    repos = {work}
    if not docs and cfg.layout == "beside":
        project = find_project(work)
        repos.add(project.root)
        for target in read_targets(work):
            repos.add(target_folder(project, resolve_target_path(project.root, target.path)))
    paths = ["--", artifact + ".md"] if docs else []
    models = set()
    for repo in repos:
        if not ref_exists(repo, "HEAD"):
            continue
        # A saved document is evidence even without a trailer. For code, unrelated
        # repository history says nothing about this particular item and task.
        if not old:
            if docs:
                # "work new" commits blank templates. A first draft may still be uncommitted.
                revisions = run_git(repo, "log", "--all", "--format=%s%x1f%(trailers:key=Factory-Work,valueonly)",
                                    *paths)
                old = any(line and line != f"{tag}: open work item\x1f{tag}" for line in revisions.splitlines())
            else:
                item_id = tag.partition("/")[0]
                scoped = rf"(^|[^[:alnum:]_-]){item_id}[/:[:space:]]+{artifact}([^[:alnum:]_-]|$)"
                old = bool(run_git(repo, "log", "--all", "-1", "--format=%H", "--extended-regexp",
                                   "--grep=" + scoped))
                if not old and repo == work:
                    old = bool(run_git(work, "log", "--all", "-1", "--format=%H", "--",
                                       f"{artifact}.md", f"tasks/{artifact}.md"))
        history = run_git(repo, "log", "--all", "--format=%(trailers:key=Factory-Work,valueonly,separator=%x2C)%x1f"
                          "%(trailers:key=Factory-Role,valueonly,separator=%x2C)%x1f"
                          "%(trailers:key=Factory-Model,valueonly,separator=%x2C)",
                          "--fixed-strings", "--grep=Factory-Work: " + tag, *paths)
        for line in history.splitlines():
            fields = line.split("\x1f")
            if len(fields) == 3 and tag in fields[0].split(",") and role in fields[1].split(","):
                if "," in fields[2]:
                    return None, True
                models.add(fields[2].split(" (")[0])
    if not models:
        return None, old
    bindings = [profile_table(cfg, host).roles[role] for host in APPS]
    vendors = [{vendor for spec in bindings for mapping in (spec.bindings, spec.fallback)
                for vendor, binding in mapping.items() if binding.model == model} for model in models]
    unique = set.union(*vendors)
    if len(unique) == 1 and all(vendors):
        return unique.pop(), False
    return None, True


def _attribution(work, cfg, artifact, author, previous, decision, ambiguous=False, *, current_log=None):
    if previous:
        if author and previous["author"] != author:
            raise ValueError("author conflicts with frozen assignment")
        return previous["author"], previous["policy"]["origin"]
    inferred, mixed = recover_author(work, cfg, artifact, current_log=current_log)
    if inferred and author and author != inferred:
        raise ValueError("author conflicts with recorded attribution")
    author = inferred or author
    if author not in APPS:
        raise ValueError("unknown original author, supply --author")
    if not decision and (mixed or ambiguous):
        raise ValueError(f"record an author decision '<approver>: author {artifact} {author}' "
                         "and supply --author and --decision")
    if decision:
        approved = _decision(work, cfg, decision)
        expected = f"{approved['approver']}: author {artifact} {author}"
        if approved["decision"] != expected:
            raise ValueError(f"{decision}: expected author decision '{expected}'")
        inferred = author
    return author, inferred


def implementation(work, cfg, artifact, commits, author, decision, current_log):
    """Prepare attribution for a failed quick run before the first review, without consuming round one."""
    author, origin = _attribution(work, cfg, artifact, author, None, decision, current_log=current_log)
    row = dict(version=1, item=work.name, artifact=artifact, round=0, identity=commits, revision=None,
               author=author, policy=team(cfg, origin or author, author), roster={})
    if decision:
        row["attribution"] = _decision(work, cfg, decision)
    row["digest"] = digest(row)
    return row


def contextual_role(work, cfg, artifact, role, host, author, fallback, decision=None) -> ResolvedRole:
    """Resolve a reviewer without writing the decision or making an assignment."""
    saved = active_assignment(work, artifact)
    if decision:
        _decision(work, cfg, decision)
    author, origin = _attribution(work, cfg, artifact, author, saved, decision)
    if saved:
        entry = saved["policy"]["roles"].get(role)
        if entry is None:
            raise ValueError("unknown role in saved policy")
        if entry["resolved"]["run_as"] == "main":
            return resolve_role(profile_table(cfg, host), role, host, author, fallback)
        return ResolvedRole(**entry["fallback" if fallback else "resolved"])
    current = resolve_role(profile_table(cfg, host), role, host, author, fallback)
    if current.run_as == "main" or not origin or origin == host:
        return current
    return resolve_role(profile_table(cfg, origin), role, origin, author, fallback)


def same_revision(left, right):
    """A complete target map is independent of the order of the targets."""
    if left == right:
        return True
    if "@" not in left or "@" not in right:
        return False
    from swfactory.panel import parse_target_commits
    a, b = parse_target_commits(left), parse_target_commits(right)
    return len(a) == len(left.split(",")) and len(b) == len(right.split(",")) and a == b


def code_identity(paths, item, *, bare=False):
    """Match the frozen representation. Explicit targets always require a complete map."""
    from swfactory.mergegate import format_target_commits
    from swfactory.targets import target_heads

    heads = target_heads(paths, item)
    if heads:
        return format_target_commits(heads)
    if paths.layout == "beside":
        root = run_git(paths.root, "rev-parse", "HEAD")
        return root if bare else format_target_commits({".": root})
    ref = f"refs/heads/{item.branch}" if item.branch else "HEAD"
    return run_git(paths.root, "rev-parse", ref)


def _validate_identity(work, cfg, artifact, identity, revision):
    if artifact in ("spec", "plan"):
        if type(revision) not in (int, str) or parse_revision(str(revision)) != revision or not re.fullmatch("[0-9a-f]{64}", identity):
            raise ValueError("a document needs its SHA-256 and a positive revision")
        return
    commit = r"[0-9a-f]{40}(?:[0-9a-f]{24})?"
    if revision is not None:
        raise ValueError("a task uses a commit instead of a document revision")
    recorded = {target.path for target in read_targets(work)}
    if re.fullmatch(commit, identity):
        if recorded:
            raise ValueError("expected a full target commit map")
        return
    from swfactory.panel import parse_target_commits
    targets = parse_target_commits(identity)
    if not recorded and cfg.layout == "beside":
        recorded = {"."}  # the root-only product before any explicit target is recorded
    if set(targets) != recorded:
        raise ValueError("target commit map differs from the recorded targets")
    if len(targets) != len(identity.split(",")) or not all(re.fullmatch(commit, sha) for sha in targets.values()):
        raise ValueError("expected unique targets and full commit IDs")


def _rules(row):
    return {"surface": False, "last_task": False, "start": None, **row.get("rules", {})}


def change_text(previous: dict, row: dict) -> str:
    """Bind the owner's words to the original assignment and the proposed replacement."""
    proposal = dict(previous=previous["digest"], policy=row["policy"], roster=row["roster"], rules=_rules(row))
    return f"change roster {row['artifact']} r{row['round']} {digest(proposal)}"


def freeze(work: Path, cfg: ProjectConfig, artifact: str, number: int, host: str, author: str | None,
           identity: str, roles: list[str], *, revision: int | str | None = None, decision: str | None = None,
           ambiguous: bool = False, fresh: bool = False, rules: dict | None = None,
           before_save=None) -> dict:
    """Save a document SHA-256 and canonical revision, or a commit or formatted target commit map.

    Older rounds are immutable. Only a cited decision applies today's settings to older work.
    """
    if cfg.orchestration is None or number < 1 or not roles or not identity:
        raise ValueError("an opted-in project, round, roles and artifact identity are required")
    _validate_identity(work, cfg, artifact, identity, revision)
    previous = active_assignment(work, artifact)
    if number != (previous["round"] + 1 if previous else 1):
        raise ValueError("expected the next round")
    author, origin = _attribution(work, cfg, artifact, author, previous, decision, ambiguous)
    policy = previous["policy"] if previous and not decision else team(cfg, origin or host, author)
    roster = {role: members(policy, role) for role in roles}
    row = dict(version=1, item=work.name, artifact=artifact, round=number, identity=identity,
               revision=revision, fresh=fresh, author=author, policy=policy, roster=roster)
    if rules is not None:
        row["rules"] = rules
    if previous and previous["round"] and not decision:
        if previous["roster"] != roster or _rules(previous) != _rules(row):
            raise ValueError(f"record a decision '<approver>: {change_text(previous, row)}' before changing reviews")
    if decision:
        first = 0 if _assignment_path(work, artifact, 0).exists() else 1
        earlier = [read_round(work, artifact, n) for n in range(first, number)]
        if any(old.get(field, {}).get("id") == decision for old in earlier
               for field in ("attribution", "change", "decision")):
            raise ValueError("decision already used for this artifact")
        approval = _decision(work, cfg, decision)
        if not previous:
            row["attribution"] = approval
        else:
            expected = f"{approval['approver']}: {change_text(previous, row)}"
            if approval["decision"] != expected:
                raise ValueError(f"{decision}: expected roster decision '{expected}'")
            row["change"] = dict(approval, effective_round=number, old=previous["roster"], new=roster,
                                 old_rules=_rules(previous), new_rules=_rules(row))
    if all(role.startswith(("lens-", "doc-reviewer-")) for role in roles):
        from swfactory.roster import validate_next
        due, _ = validate_next(work, row)
        if before_save:
            before_save(work, row, due)
    row["digest"] = digest(row)
    _create_assignment(work, row)
    return row


def preview(cfg, rules, host: str, author: str, track: str, number: int) -> dict:
    """Return eligible and conditional roles without reserving or writing assignments."""
    if cfg.orchestration is None or number < 1:
        raise ValueError("enable orchestration and supply a positive round")
    policy = team(cfg, host, author)
    mode = policy["verification"]
    from swfactory.evidence import preview as capability
    assignments = {}
    for name in policy["roles"]:
        condition = "always"
        if name.startswith("lens-"):
            lens = name.removeprefix("lens-")
            condition = (str(rules.when.get(track, {}).get(lens, "always"))
                         if lens in rules.tracks.get(track, []) else "off")
        elif name.startswith("doc-reviewer-"):
            if track == "fix" or (track == "feature" and name.endswith("-a")):
                condition = "off"
        reviewers = []
        for peer in members(policy, name):
            first = peer["rounds"] == "first" and number > 1
            main = policy["roles"][name]["resolved"]["run_as"] == "main"
            command = not main and not (peer["provider"] == host == "claude")
            available = capability(mode, peer["provider"], command=command)
            reviewers.append(dict(peer, applicability="only if unresolved" if first and condition != "off" else condition,
                                  required=[] if mode == "off" else ["model", "effort"],
                                  **available))
        assignments[name] = reviewers
    return dict(host=host, author=author, track=track, round=number, verification=mode,
                lead=policy["roles"]["author"]["resolved"], roles=assignments,
                ready=mode != "required", proof=False)


def current_policy(cfg, row):
    """Earlier assignments retain defaults and peer bindings captured at first dispatch."""
    if cfg.orchestration is None:
        raise ValueError("orchestration is no longer enabled")
    if row["policy"]["verification"] != cfg.orchestration["verification"]:
        raise ValueError("verification changed during the assignment")
    if any(members(row["policy"], role) != group for role, group in row["roster"].items()):
        raise ValueError("saved roster does not match the frozen policy")


def acceptance_text(work, row, *, summary=None):
    """An exception applies only to the exact saved summary that the owner saw."""
    from swfactory.verdict import panel_path

    artifact, number = row["artifact"], row["round"]
    if summary is None:
        summary = panel_path(work, artifact, number).read_text(encoding="utf-8")
    checksum = hashlib.sha256(summary.encode()).hexdigest()
    return f"accept unresolved {artifact} r{number} {checksum}"


def accepted(work, cfg, row, ref, *, summary=None):
    if not ref:
        return False
    decision = _decision(work, cfg, ref, active=True)
    if decision["decision"] != decision["approver"] + ": " + acceptance_text(work, row, summary=summary):
        raise ValueError(f"{ref}: missing explicit acceptance for this exact panel")
    return decision
