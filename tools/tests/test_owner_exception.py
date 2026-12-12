"""Owner decisions stay attached to the reviewed objections."""
import hashlib
import re
from pathlib import Path

import pytest

from swfactory import cli
from swfactory.approvals import ApprovalError, latest_approval
from swfactory.assignments import latest
from test_cli_roster import SHA, approve, document, review
from test_roster import BLOCK, vote


def decision(work, output, artifact="spec"):
    line = next(s for s in output.splitlines() if s.startswith("Decision text for explicit owner acceptance only: "))
    text = line.split(": ", 1)[1]
    (work / "decisions.md").write_text(f"| D01 | date | Alice: {text} | accepted risk | |\n", encoding="utf-8")
    (work / f"reviews/disposition-{artifact}-r1.md").write_text("R1 deferred with owner approval")
    return text


def reviewed(review, capsys, *, final=True, changes=True):
    work, invoke, _ = review
    cfg = work.parents[2] / "sw-factory.yaml"
    if final:
        cfg.write_text(cfg.read_text() + "review:\n  max_rounds: 1\n")
    (work / "spec.md").write_text("Status: rev 1\nBody")
    assert invoke("spec") == 0
    row = latest(work, "spec")
    vote(work, row, "doc-reviewer-b", "second", BLOCK if changes else b"VERDICT: PASS")
    capsys.readouterr()
    assert document(work) == int(changes)
    output = capsys.readouterr().out
    if final and changes:
        decision(work, output)
    return work, output


def test_approval_snapshot(review, capsys):
    work, _ = reviewed(review, capsys)
    panel = work / "reviews/spec-r1-panel.md"
    original = panel.read_text(encoding="utf-8").encode()
    assert b"omission" in original
    checksum = hashlib.sha256(original).hexdigest()
    archive = work / f"reviews/accepted/{checksum}.md"
    assert approve(work, "--accept-unresolved", "D01") == 0
    saved = work / "approvals/spec-rev1.md"
    text = saved.read_text(encoding="utf-8")
    assert "Exception verdict: CHANGES" in text
    assert "Exception decision: D01" in text
    assert f"Exception summary: {checksum}" in text
    assert f"Exception snapshot: reviews/accepted/{checksum}.md" in text
    assert latest_approval(work, "spec").quote == "I approve"
    vote(work, latest(work, "spec"), "doc-reviewer-b", "second")
    document(work)
    assert panel.read_text(encoding="utf-8").encode() != original
    assert archive.read_bytes() == original
    for bad in ("", "Exception decision: nope", "Exception decision: D01\nException decision: D01"):
        saved.write_text(text.replace("Exception decision: D01", bad), encoding="utf-8")
        with pytest.raises(ApprovalError):
            latest_approval(work, "spec")


@pytest.mark.parametrize("bad", ["missing", "blank", "wrong", "extra", "ambiguous", "superseded",
                                 "superseded_list", "no disposition", "empty disposition", "stale", "conflict"])
def test_invalid_decision(review, capsys, bad):
    work, _ = reviewed(review, capsys)
    d = work / "decisions.md"
    line = d.read_text()
    disposition = work / "reviews/disposition-spec-r1.md"
    if bad == "missing":
        d.unlink()
    elif bad == "blank":
        d.write_text(line.replace("accepted risk", " "))
    elif bad == "wrong":
        d.write_text(line.replace("spec r1", "spec r2"))
    elif bad == "extra":
        d.write_text(line.replace("Alice: ", "Alice: do not "))
    elif bad == "ambiguous":
        d.write_text(line * 2)
    elif bad.startswith("superseded"):
        ids = "D01" if bad == "superseded" else "D03, D01"
        d.write_text(line + f"| D04 | date | Alice: withdraw | reason | {ids} |\n")
    elif bad == "no disposition":
        disposition.unlink()
    elif bad == "empty disposition":
        disposition.write_text("\n ")
    elif bad == "conflict":
        folder = work / "reviews/accepted"
        folder.mkdir()
        digest = re.search(r"[0-9a-f]{64}", line)[0]
        (folder / f"{digest}.md").write_text("Other review")
    else:
        vote(work, latest(work, "spec"), "doc-reviewer-b", "second", BLOCK)
        assert document(work) == 1
    assert approve(work, "--accept-unresolved", "D01") != 0
    assert not (work / "approvals/spec-rev1.md").exists()


@pytest.mark.parametrize("change", ["decision", "disposition", "summary", "receipt", "document",
                                    "vote", "targets", "policy", "round"])
def test_approval_recheck(review, capsys, monkeypatch, change):
    from swfactory import approvals

    work, _ = reviewed(review, capsys)
    now = approvals._now
    changed = []

    def during_approval():
        cfg = work.parents[2] / "sw-factory.yaml"
        paths = {"decision": work / "decisions.md", "disposition": work / "reviews/disposition-spec-r1.md",
                 "summary": work / "reviews/spec-r1-panel.md", "document": work / "spec.md",
                 "receipt": work / "assignments/spec/reports/r1-doc-reviewer-b--second.json",
                 "vote": work / "reviews/spec-r1-doc-reviewer-b--second.md"}
        if change == "targets":
            (work / "targets.yaml").write_text("- path: .\n  base: main\n  branch: changed\n  start: " + SHA)
        elif change == "policy":
            cfg.write_text(cfg.read_text().replace("max_rounds: 1", "max_rounds: 2"))
        elif change == "round":
            assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "spec", "--round", "2",
                             "--host", "openai", "--author", "openai", "--revision", "1",
                             "--project", str(work)]) == 0
        else:
            path = paths[change]
            data = path.read_bytes()
            path.write_bytes(data.replace(b"accepted risk", b"new reason") if change == "decision" else data + b"!")
        changed.append(change)
        return now()

    monkeypatch.setattr(approvals, "_now", during_approval)
    assert approve(work, "--accept-unresolved", "D01") != 0
    assert changed == [change]
    assert not (work / "approvals/spec-rev1.md").exists()


@pytest.mark.parametrize("kind", ["legacy", "task", "pass"])
def test_unsupported_approval(review, capsys, kind):
    work, _, _ = review
    if kind == "legacy":
        (work.parents[2] / "sw-factory.yaml").write_text("project: Test\napprovers: [Alice]\n")
    elif kind == "pass":
        reviewed(review, capsys, changes=False)
    args = ["approve", "FEA-9", "task" if kind == "task" else "spec", "--rev", "1", "--quote", "Yes",
            "--approver", "Alice", "--commit", SHA, "--project", str(work)]
    assert cli.main(args + ["--accept-unresolved", "D01"]) != 0
    assert "--accept-unresolved" in capsys.readouterr().err
    assert not (work / "approvals").exists()
    assert cli.main(args) == 0
    record = latest_approval(work, args[2])
    assert record.quote == "Yes" and "Exception" not in record.path.read_text()


@pytest.mark.parametrize("final,changes", [(True, True), (False, True), (True, False)])
def test_printed_decision(review, capsys, final, changes):
    from swfactory.roster import begin_attempt
    work, output = reviewed(review, capsys, final=final, changes=changes)
    assert ("accept unresolved spec r1 " in output) == (final and changes)
    assert ("reviews/disposition-spec-r1.md" in output) == (final and changes)
    if final and changes:
        assert approve(work, "--accept-unresolved", "D01") == 0
    begin_attempt(work, latest(work, "spec"), "doc-reviewer-b", "second")
    capsys.readouterr()
    assert document(work) == 2
    output = capsys.readouterr().out
    assert "accept unresolved" not in output and "disposition-spec" not in output


def check_guidance(command, capsys):
    with pytest.raises(SystemExit) as result:
        cli.main([command, "--help"])
    assert result.value.code == 0
    root = Path(__file__).resolve().parents[2]
    for text in [capsys.readouterr().out, *(p.read_text(encoding="utf-8") for p in
                 [root / "docs/guide/reference.md", root / "skills/orchestrate/SKILL.md"])]:
        normalized = "".join(text.split())
        for example in ("--accept-unresolved", "latest", "reviews/disposition-<artifact>-r<N>.md",
                        "<approver>: accept unresolved <artifact> r<N> <digest>"):
            assert "".join(example.split()) in normalized


def test_decision_guidance(capsys):
    check_guidance("approve", capsys)
