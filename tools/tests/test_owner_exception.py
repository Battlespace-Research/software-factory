"""Owner decisions stay attached to the reviewed objections."""
import hashlib
import json
import re
from pathlib import Path

import pytest

from swfactory import cli
from swfactory.approvals import ApprovalError, latest_approval
from swfactory.assignments import latest
from swfactory.gitutil import run_git
from test_cli_roster import SHA, approve, document, review
from test_mergegate import head, py
from test_roster import BLOCK, PASS, vote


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
    approval = latest_approval(work, "spec")
    assert approval.quote == "I approve"
    assert approval.exception.decision == "D01" and approval.exception.snapshot == f"reviews/accepted/{checksum}.md"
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


def commit_records(root):
    run_git(root, "add", "--", "sw-factory", "sw-factory.yaml", "REVIEW.md")
    run_git(root, "commit", "-q", "-m", "Record review")


def freeze_code(work, task="T1", number=1):
    assert cli.main(["role", "freeze", "--host", "openai", "--author", "openai",
                     "--item", "FEA-1", "--artifact", task, "--round", str(number),
                     "--project", str(work.parents[2])]) == 0
    return latest(work, task)


def prepare_gate(repo, capsys, marker, *, beside=None, mode="changes", exit_code=0):
    """Commit the review records after freezing the original product commit."""
    if beside:
        root = beside.records
        layout = "layout: beside\nproduct_root: ../../repo\n"
    else:
        root = repo
        layout = ""
        run_git(repo, "switch", "-q", "-c", "sw-factory/FEA-1-demo")
    work = root / "sw-factory/work/FEA-1-demo"
    work.mkdir(exist_ok=True, parents=True)
    verify = py(f"from pathlib import Path; Path('{marker.as_posix()}').touch(); raise SystemExit({exit_code})")
    orchestration = "" if mode == "legacy" else "orchestration: {}\n"
    (root / "sw-factory.yaml").write_text(
        f"project: Test\n{layout}approvers: [Alice]\nreview:\n  max_rounds: 1\n"
        f"verify:\n  quick: q\n  full: {json.dumps(verify)}\n{orchestration}", encoding="utf-8")
    (root / "REVIEW.md").write_text("""---
lenses: [correctness]
tracks:
  fix: [correctness]
  feature: [correctness]
  epic: [correctness]
---
## Lens: correctness
- Check the result.
""")
    commit_records(root)
    args = ["gate", "FEA-1", "--spot-check", "checked", "--project", str(root)]
    if mode == "legacy":
        return work, args + ["--reviewed-commit", head(repo)], head(repo)
    row = freeze_code(work)
    vote(work, row, data=BLOCK if mode == "changes" else PASS)
    capsys.readouterr()
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == int(mode == "changes")
    output = capsys.readouterr().out
    if mode == "changes":
        assert "reviews/disposition-T1-r1.md" in output
        decision(work, output, "T1")
    commit_records(root)
    return work, args, row["identity"]


ACCEPT = ["--accept-unresolved", "D01"]


@pytest.mark.parametrize("mode", ["legacy", "pass"])
def test_unsupported_gate(git_repo, capsys, tmp_path, mode):
    marker = tmp_path / "verified"
    work, args, _ = prepare_gate(git_repo, capsys, marker, mode=mode)
    assert cli.main(args + ACCEPT) != 0
    assert "--accept-unresolved" in capsys.readouterr().err
    assert not marker.exists() and not (work / "merge-gate.md").exists()
    assert cli.main(args) == 0
    assert marker.exists() and "Exception" not in (work / "merge-gate.md").read_text(encoding="utf-8")


def test_gate_help(capsys):
    check_guidance("gate", capsys)


@pytest.mark.parametrize("multi,exit_code", [(False, 0), (True, 0), (False, 7)])
def test_gate_decision(request, git_repo, tmp_path, capsys, multi, exit_code):
    beside = request.getfixturevalue("beside_project") if multi else None
    marker = tmp_path / "verified"
    work, args, identity = prepare_gate(git_repo, capsys, marker, beside=beside, exit_code=exit_code)
    expected = f".@{head(git_repo)}, plugins/radio@{head(beside.radio)}" if multi else identity
    assert identity == expected
    assert cli.main(args) != 0
    assert cli.main(args + ACCEPT + ["--reviewed-commit", "a" * 40]) != 0
    assert not marker.exists()
    panel = work / "reviews/T1-r1-panel.md"
    data = panel.read_text(encoding="utf-8").encode()
    checksum = hashlib.sha256(data).hexdigest()
    archive = f"reviews/accepted/{checksum}.md"
    assert cli.main(args + ACCEPT + ["--reviewed-commit", identity]) == int(bool(exit_code))
    assert marker.exists()
    saved = (work / "merge-gate.md").read_text(encoding="utf-8")
    assert saved.startswith("GATE: FAIL" if exit_code else "GATE: PASS")
    assert saved.split("## Owner exception\n")[1].splitlines() == [
        "Exception verdict: CHANGES", "Exception artifact: T1", f"Exception identity: {identity}",
        "Exception round: 1", "Exception decision: D01", f"Exception summary: {checksum}",
        f"Exception snapshot: {archive}"]
    if multi:
        vote(work, latest(work, "T1"), data=PASS)
        assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) in (0, 1)
        assert panel.read_text(encoding="utf-8").encode() != data
    else:
        # The records commit advanced the in-project branch. The old round cannot combine again.
        assert head(git_repo) != identity
        panel.unlink()
    assert b"omission" in data and (work / archive).read_bytes() == data


@pytest.mark.parametrize("change", ["task", "round", "identity", "policy", "vote", "receipt",
                                    "summary", "targets", "decision", "disposition"])
def test_gate_recheck(git_repo, tmp_path, capsys, monkeypatch, change):
    from swfactory.assignments import digest

    marker = tmp_path / "verified"
    work, args, _ = prepare_gate(git_repo, capsys, marker)
    report = work / "merge-gate.md"
    report.write_text("earlier report")
    commit_records(git_repo)
    run = cli.run_gate
    changed = []

    def verify(*a, **kw):
        result = run(*a, **kw)
        assert result.ok and marker.exists()
        if change == "task":
            freeze_code(work, task="T2")
        elif change == "round":
            freeze_code(work, number=2)
        elif change == "identity":
            path = work / "assignments/T1/r1.json"
            row = json.loads(path.read_text())
            row["identity"] = head(git_repo)
            del row["digest"]
            row["digest"] = digest(row)
            path.write_text(json.dumps(row))
        elif change == "targets":
            (work / "targets.yaml").write_text("- path: .\n  base: main\n  branch: changed\n  start: " + SHA)
        else:
            path = {"policy": git_repo / "REVIEW.md", "decision": work / "decisions.md",
                    "disposition": work / "reviews/disposition-T1-r1.md",
                    "vote": work / "reviews/T1-r1-correctness.md",
                    "receipt": work / "assignments/T1/reports/r1-lens-correctness--primary.json",
                    "summary": work / "reviews/T1-r1-panel.md"}[change]
            content = path.read_bytes()
            path.write_bytes(content.replace(b"accepted risk", b"other reason") if change == "decision"
                             else content + b"!")
        changed.append(change)
        return result

    monkeypatch.setattr(cli, "run_gate", verify)
    assert cli.main(args + ACCEPT) != 0
    assert changed == [change]
    assert report.read_text() == "earlier report"


def test_gate_decision_refusals(git_repo, tmp_path, capsys):
    marker = tmp_path / "verified"
    work, args, _ = prepare_gate(git_repo, capsys, marker)
    d = work / "decisions.md"
    disposition = work / "reviews/disposition-T1-r1.md"
    original, reason = d.read_text(), disposition.read_text()
    for line in ("", original * 2, original.replace("accepted risk", ""),
                 original.replace("T1 r1", "T1 r2"), original.replace("Alice: ", "Alice: cancel "),
                 original + "| D04 | date | Alice: withdraw | reason | D03, D01 |\n"):
        d.write_text(line)
        commit_records(git_repo)
        assert cli.main(args + ACCEPT) != 0 and not marker.exists()
    d.write_text(original)
    for text in (" ", None):
        if text is None:
            disposition.unlink()
        else:
            disposition.write_text(text)
        commit_records(git_repo)
        assert cli.main(args + ACCEPT) != 0 and not marker.exists()
    disposition.write_text(reason)
    freeze_code(work, number=2)
    commit_records(git_repo)
    assert cli.main(args + ACCEPT) != 0 and not marker.exists()
    assert "INCOMPLETE" in capsys.readouterr().err
    assert not (work / "merge-gate.md").exists()


def test_prior_round_decision(review, capsys):
    work, _ = reviewed(review, capsys)
    assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "spec", "--round", "2",
                     "--host", "openai", "--author", "openai", "--revision", "1",
                     "--project", str(work)]) == 0
    assert approve(work, *ACCEPT) != 0
    assert "INCOMPLETE" in capsys.readouterr().err
    row = latest(work, "spec")
    for role, peers in row["roster"].items():
        for peer in peers:
            vote(work, row, role, peer["id"], BLOCK)
    assert cli.main(["panel", "combine", str(work), "--document", "spec", "--revision", "1", "--round", "2"]) == 1
    (work / "reviews/disposition-spec-r2.md").write_text("Deferred")
    assert approve(work, *ACCEPT) != 0
    assert "exact panel" in capsys.readouterr().err
    assert not (work / "approvals/spec-rev1.md").exists()


def test_gate_decision_previous_round(beside_project, tmp_path, capsys):
    marker = tmp_path / "verified"
    work, args, _ = prepare_gate(beside_project.product, capsys, marker, beside=beside_project)
    row = freeze_code(work, number=2)
    vote(work, row, data=BLOCK)
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "2"]) == 1
    (work / "reviews/disposition-T1-r2.md").write_text("Deferred")
    commit_records(beside_project.records)
    assert cli.main(args + ACCEPT) != 0 and not marker.exists()
    assert "exact panel" in capsys.readouterr().err
    assert not (work / "merge-gate.md").exists()
