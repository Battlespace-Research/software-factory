"""Opt-in document checkpoints and the common saved-panel check."""
from __future__ import annotations

import hashlib
import re
from pathlib import Path

from swfactory.assignments import latest, read_round
from swfactory.document_revision import parse_revision
from swfactory.panel import PanelResult
from swfactory.roster import aggregate
from swfactory.tracks import track_for_id
from swfactory.verdict import DEFAULT_NIT_CAP, panel_path


def document_roles(work: Path) -> list[str]:
    track = track_for_id(work.name)
    if track == "epic":
        return ["doc-reviewer-a", "doc-reviewer-b"]
    if track == "feature":
        return ["doc-reviewer-b"]
    raise ValueError(f"no document panel for {track}")


def document_identity(work: Path, artifact: str, revision: str) -> str:
    """Ignore only the initial Status line, optionally following a template title."""
    if artifact not in ("spec", "plan"):
        raise ValueError("expected spec or plan")
    parse_revision(revision)
    text = (work / f"{artifact}.md").read_text(encoding="utf-8-sig")
    header = re.match(r"\A(?:# [^\n]+\n\n?)?(?P<status>Status: rev (?P<rev>\S+)[^\n]*\n?)", text)
    if not header or header["rev"] != revision:
        raise ValueError(f"{artifact}.md needs Status: rev {revision} on the first line or after its title. "
                         "Correct the header or start a fresh round for a changed revision.")
    text = text[:header.start("status")] + text[header.end("status"):]
    return hashlib.sha256(text.encode()).hexdigest()


def document_panel(work: Path, artifact: str, revision: str, number: int, *, nit_cap=DEFAULT_NIT_CAP):
    row = read_round(work, artifact, number)
    if str(row["revision"]) != str(revision) or row["identity"] != document_identity(work, artifact, revision):
        raise ValueError(f"stale {artifact} revision or content. Check Status: rev {revision} and start a fresh round")
    result, summary = aggregate(work, row, document_roles(work), nit_cap=nit_cap)
    return row, result, summary


def require_saved(work: Path, row: dict, result: PanelResult, summary: str,
                  max_rounds: int, accepted: bool) -> PanelResult:
    """accepted means the caller verified explicit owner acceptance for this round."""
    artifact, number = row["artifact"], row["round"]
    saved = panel_path(work, artifact, number)
    if result.verdict == "INCOMPLETE":
        raise ValueError(f"{artifact} panel is INCOMPLETE")
    if not saved.is_file() or saved.read_text(encoding="utf-8") != summary:
        raise ValueError(f"missing or stale panel {saved.name}")
    if result.verdict == "CHANGES":
        disposition = saved.with_name(f"disposition-{artifact}-r{number}.md")
        if not (number >= max_rounds and accepted and disposition.is_file()
                and disposition.read_text(encoding="utf-8").strip()):
            raise ValueError(f"{artifact} CHANGES requires last-round disposition and explicit owner acceptance")
    return result


def require_document(work: Path, artifact: str, revision: str, max_rounds: int, *,
                     accepted=False, nit_cap=DEFAULT_NIT_CAP) -> PanelResult:
    row = latest(work, artifact)
    if not row:
        raise ValueError(f"missing {artifact} assignment")
    current, result, summary = document_panel(work, artifact, revision, row["round"], nit_cap=nit_cap)
    return require_saved(work, current, result, summary, max_rounds, accepted)
