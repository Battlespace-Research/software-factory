"""Independent reviewer identity shared by execution evidence and assessment records."""
from __future__ import annotations

import json
import re
from pathlib import Path

from swfactory.assignments import digest
from swfactory.sessions import Refused


def is_assessment(reviewer):
    return isinstance(reviewer, str) and re.fullmatch("assessment-[0-9a-f]{20}", reviewer) is not None


def reviewer_id(failure):
    return "assessment-" + digest(failure)[:20]


def reviewer_binding(row, role):
    binding = row["policy"]["roles"].get(role, {}).get("resolved", {})
    require(binding.get("vendor") in ("openai", "claude") and binding.get("vendor") != row["author"]
            and binding.get("access") == "read-only" and binding.get("run_as") in ("headless", "subagent")
            and binding.get("role") == role, "assessment needs an independent read-only reviewer")
    return binding


def require(condition, reason):
    if not condition:
        raise Refused(reason)


def _unique(pairs):
    require(len(pairs) == len(dict(pairs)), "duplicate JSON field")
    return dict(pairs)


def parse(data):
    try:
        obj = json.loads(data, object_pairs_hook=_unique)
    except (ValueError, RecursionError) as err:
        raise Refused("invalid assessment JSON") from err
    require(isinstance(obj, dict), "expected a JSON object")
    return obj


def read(path):
    require(path.is_file(), f"missing {path.name}")
    return parse(path.read_bytes())


def path_for(work, stem, suffix):
    path = work.resolve() / "reviews" / f"{stem}-{suffix}.json"
    require(path.resolve() == path and path.parent == work.resolve() / "reviews", "invalid assessment output")
    return path


def evidence_member(row, role, reviewer, output):
    """Bind an independent assessment to its own attempt without replacing a panel vote."""
    path = Path(output).resolve()
    stem = path.name.removesuffix("-proposal.json")
    work = path.parent.parent
    require(path.name.endswith("-proposal.json") and path == path_for(work, stem, "proposal")
            and work.name == row["item"], "wrong assessment destination")
    failure = read(path_for(work, stem, "failure"))
    require(failure.pop("digest", None) == digest(failure) and failure["assignment"] == row["digest"]
            and failure["role"] == role and failure["artifact"] == row["artifact"]
            and reviewer == reviewer_id(failure), "wrong failure assignment")
    binding = reviewer_binding(row, role)
    return dict(id=reviewer, provider=binding["vendor"], model=binding["model"], effort=binding["effort"])
