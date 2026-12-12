"""Immutable team assignments. A change of host does not change the review policy."""
from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
from dataclasses import asdict
from pathlib import Path

from swfactory.config import ProjectConfig
from swfactory.gitutil import run_git
from swfactory.roles import profile_peers, profile_table, resolve_role

APPS = {"openai": "codex", "claude": "claude"}


def digest(value: dict) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def artifact_dir(work: Path, artifact: str) -> Path:
    if not re.fullmatch(r"(?:spec|plan|(?:M[1-9][0-9]*-)?T[1-9][0-9]*[a-z]?)", artifact):
        raise ValueError("expected spec, plan or a task ID")
    path = work / "assignments" / artifact
    if not path.resolve().is_relative_to(work.resolve()):
        raise ValueError("assignment outside work folder")
    return path


def read_round(work: Path, artifact: str, number: int) -> dict:
    path = artifact_dir(work, artifact) / f"r{number}.json"
    row = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(row, dict) or row.get("version") != 1 or row.get("artifact") != artifact
            or row.get("round") != number or row.get("item") != work.name
            or row.get("digest") != digest({k: v for k, v in row.items() if k != "digest"})):
        raise ValueError(f"invalid assignment {path.name}")
    return row


def latest(work: Path, artifact: str) -> dict | None:
    files = artifact_dir(work, artifact).glob("r*.json")
    number = max((int(p.stem[1:]) for p in files), default=0)
    return read_round(work, artifact, number) if number else None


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


def _decision(work: Path, cfg: ProjectConfig, ref: str) -> dict:
    """A recorded policy change is explicit and names its approver and reason."""
    if not re.fullmatch(r"D[0-9]+", ref):
        raise ValueError("expected a decision ID")
    lines = (work / "decisions.md").read_text(encoding="utf-8").splitlines()
    rows = [line.split("|") for line in lines if re.match(rf"^\|\s*{ref}\s*\|", line)]
    if len(rows) != 1 or len(rows[0]) < 6:
        raise ValueError(f"missing or ambiguous decision {ref}")
    decision, reason = (s.strip() for s in rows[0][3:5])
    approvers = [a for a in cfg.approvers if decision.startswith(a + ":")]
    if not reason or not approvers:
        raise ValueError(f"{ref}: name an approver followed by ':' and give a reason")
    return dict(id=ref, approver=approvers[0], reason=reason, decision=decision)


def recover_author(work: Path, cfg: ProjectConfig, artifact: str) -> tuple[str | None, bool]:
    """Return the vendor and whether evidence of earlier work needs an owner decision."""
    saved = latest(work, artifact)
    if saved:
        return saved["author"], False
    docs = artifact in ("spec", "plan")
    role = "author" if docs else "implementer"
    item = work.name.split("-", 2)
    tag = "-".join(item[:2]) + ("" if docs else "/" + artifact)
    old = any((work / "reviews").glob(f"{artifact}-*"))
    if not any((p / ".git").exists() for p in work.parents):
        return None, old
    paths = ["--", artifact + ".md"] if docs else []
    history = run_git(work, "log", "--format=%(trailers:key=Factory-Work,valueonly,separator=%x2C)%x1f"
                      "%(trailers:key=Factory-Role,valueonly,separator=%x2C)%x1f%(trailers:key=Factory-Model,valueonly)",
                      "--fixed-strings", "--grep=Factory-Work: " + tag, *paths)
    models = set()
    for line in history.splitlines():
        fields = line.split("\x1f")
        if len(fields) == 3 and tag in fields[0].split(",") and fields[1] == role:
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


def freeze(work: Path, cfg: ProjectConfig, artifact: str, number: int, host: str, author: str | None,
           identity: str, roles: list[str], *, revision: str | None = None, decision: str | None = None,
           ambiguous: bool = False, fresh: bool = False) -> dict:
    """Persist a complete round before any invocation. Existing rounds are never replaced."""
    if cfg.orchestration is None or number < 1 or not roles or not identity:
        raise ValueError("an opted-in project, round, roles and artifact identity are required")
    directory = artifact_dir(work, artifact)
    previous = latest(work, artifact)
    if number != (previous["round"] + 1 if previous else 1):
        raise ValueError("expected the next round")
    if previous:
        if author and previous["author"] != author:
            raise ValueError("author conflicts with frozen assignment")
        author = previous["author"]
    else:
        inferred, mixed = recover_author(work, cfg, artifact)
        if inferred and author and author != inferred:
            raise ValueError("author conflicts with the recorded attribution")
        author = inferred or author
        ambiguous = ambiguous or mixed
    if host not in APPS or author not in APPS or (ambiguous and not previous and not decision):
        raise ValueError("record the author decision and supply --author")
    origin = previous["policy"]["origin"] if previous else host
    policy = team(cfg, origin, author)
    if previous and previous["policy"] != policy and not decision:
        raise ValueError("review policy changed without a recorded decision")
    roster = {role: members(policy, role) for role in roles}
    row = dict(version=1, item=work.name, artifact=artifact, round=number, identity=identity,
               revision=revision, fresh=fresh, author=author, policy=policy, roster=roster)
    if decision:
        approval = _decision(work, cfg, decision)
        if ambiguous and not previous and not re.search(rf"\b{author}\b", approval["decision"]):
            raise ValueError("the decision must name the responsible author vendor")
        row["change"] = dict(approval, effective_round=number,
                             old=previous["roster"] if previous else {}, new=roster)
    row["digest"] = digest(row)
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=directory, mode="w", encoding="utf-8", delete=False) as stream:
        tmp = Path(stream.name)
        json.dump(row, stream, sort_keys=True, indent=2)
    try:
        os.link(tmp, directory / f"r{number}.json")
    finally:
        tmp.unlink()
    return row


def preview(cfg, rules, host: str, author: str, track: str, number: int) -> dict:
    """Return eligible and conditional roles without reserving or writing assignments."""
    if cfg.orchestration is None or number < 1:
        raise ValueError("enable orchestration and supply a positive round")
    policy = team(cfg, host, author)
    mode = policy["verification"]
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
            sources = ["modelUsage (model only)"] if peer["provider"] == "claude" else []
            reviewers.append(dict(peer, applicability="only if unresolved" if first and condition != "off" else condition,
                                  required=[] if mode == "off" else ["model", "effort"],
                                  sources=sources, gaps=["effort"] if sources else ["model", "effort"],
                                  evidence_ready=mode != "required"))
        assignments[name] = reviewers
    return dict(host=host, author=author, track=track, round=number, verification=mode,
                lead=policy["roles"]["author"]["resolved"], roles=assignments,
                ready=mode != "required", proof=False)

