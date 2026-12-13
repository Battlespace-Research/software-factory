"""Present review findings without reinterpreting the panel verdict."""
from __future__ import annotations

from dataclasses import asdict
from pathlib import Path

from swfactory.roster import is_advisory
from swfactory.reviewmd import ReviewConfig
from swfactory.verdict import ReviewFormatError, read_review_file


PRIORITIES = ("blocking", "recommended", "informational")


def _normalized(value: str) -> str:
    return " ".join(value.split())


def _priority(source: dict) -> str:
    severity = source["severity"]
    if severity == "blocker" or (severity == "major" and source["authority"] == "binding"):
        return "blocking"
    return "informational" if severity == "nit" else "recommended"


def summarize(review_config: ReviewConfig, sources: list[str]) -> dict:
    """Read reports in argument order. Retain provenance even for a finding-free CHANGES."""
    result = {name: [] for name in PRIORITIES}
    result["reviews"] = []
    groups = {}
    for source in sources:
        lens, _, filename = source.partition("=")
        if not lens or not filename.strip():
            raise ValueError(f"expected LENS=FILE, got {source!r}")
        if lens not in review_config.lenses:
            raise ValueError(f"unknown lens {lens!r} in REVIEW.md")
        try:
            review = read_review_file(Path(filename), lens, review_config.nit_cap)
        except (OSError, ReviewFormatError) as error:
            raise ValueError(f"{source}: {error}") from error
        origin = {
            "lens": lens, "file": filename, "verdict": review.verdict,
            "authority": "advisory" if is_advisory("lens-" + lens) else "binding",
        }
        result["reviews"].append(origin)
        for finding in review.findings:
            location = _normalized(finding.location)
            # Without a location even equal descriptions may concern different defects.
            key = (location, _normalized(finding.summary)) if location else object()
            groups.setdefault(key, []).append({**origin, **asdict(finding)})

    for entries in groups.values():
        priorities = {_priority(entry) for entry in entries}
        bucket = next(name for name in PRIORITIES if name in priorities)
        # A binding minor cannot turn another reviewer's advisory blocker into a binding one.
        binding = any(e["authority"] == "binding" and _priority(e) == bucket for e in entries)
        opinions = {(e["severity"], _normalized(e["fix"]), e["verdict"]) for e in entries}
        result[bucket].append({
            "location": entries[0]["location"], "summary": entries[0]["summary"],
            "authority": "binding" if binding else "advisory",
            "disagreement": len(opinions) > 1, "sources": entries,
        })
    return result
