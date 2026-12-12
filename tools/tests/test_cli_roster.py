"""CLI opt-in review exercises. No vendor executable is launched."""
import json
import re
from types import SimpleNamespace

import pytest

from swfactory import cli, session_cli
from swfactory.assignments import latest


SHA = "a" * 40


@pytest.fixture
def review(tmp_path, tmp_path_factory, monkeypatch):
    tmp_path = tmp_path / "product"
    tmp_path.mkdir()
    monkeypatch.delenv("FACTORY_HOME", raising=False)
    work = tmp_path / "sw-factory/work/FEA-9-demo"
    work.mkdir(parents=True)
    (tmp_path / "sw-factory.yaml").write_text("""project: Test
approvers: [Alice]
orchestration:
  profiles:
    codex:
      reviewers:
        lens-correctness: &extra
          - {id: second, provider: openai, model: extra-reviewer, effort: high, rounds: all}
        doc-reviewer-b: *extra
""")
    (tmp_path / "REVIEW.md").write_text("""---
lenses: [correctness]
tracks:
  fix: [correctness]
  feature: [correctness]
  epic: [correctness]
---
## Lens: correctness
- Verify observed behavior.
""")
    (tmp_path / "prompt").write_text("Managed input")
    staging = tmp_path_factory.mktemp("briefs")
    monkeypatch.setattr(cli, "_reviewed_commit", lambda work: SHA)
    monkeypatch.setattr(session_cli, "code_identity", lambda *args, **kwargs: cli._reviewed_commit(work))
    calls = []

    def invoke(artifact="T1", reviewer="primary", vote="PASS", *, observation=None, fail=False):
        role = "lens-correctness" if artifact == "T1" else "doc-reviewer-b"
        label = role.removeprefix("lens-")
        suffix = "" if reviewer == "primary" else f"--{reviewer}"
        output = work / f"reviews/{artifact}-r1-{label}{suffix}.md"
        prompt = staging / f"{artifact}-{role}-{reviewer}.md"
        prompt.write_text(f"Independent review for {role}/{reviewer}")

        def fake(inv, resolved, text, stage, **kwargs):
            assert not stage.is_relative_to(work)
            assert text == f"Independent review for {role}/{reviewer}"
            calls.append(resolved.model)
            stage.write_text(f"VERDICT: {vote}")
            return SimpleNamespace(ok=not fail, out_path=stage, observation=observation, stderr_tail="failed",
                                   suggest_fallback=False)

        monkeypatch.setattr(cli, "run_invocation", fake)
        revision = ["--revision", "1"] if artifact != "T1" else []
        return cli.main(["role", "run", role, "--host", "openai", "--item", "FEA-9",
                         "--author", "openai", "--artifact", artifact, "--round", "1",
                         "--reviewer", reviewer, "--out", str(output), "--prompt", str(prompt),
                         "--project", str(tmp_path), *revision])

    return work, invoke, calls


def test_primary_pass_cannot_hide_peer_changes(review, capsys):
    work, invoke, calls = review
    freeze = ["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
              "--host", "openai", "--author", "openai", "--project", str(work)]
    assert cli.main(freeze) == 0
    assert json.loads(capsys.readouterr().out)["artifact"] == "T1"
    assert latest(work, "T1")["identity"] == SHA
    combine = ["panel", "combine", str(work), "--task", "T1", "--round", "1"]
    assert invoke() == 0
    assert cli.main(combine) == 2
    assert "INCOMPLETE" in capsys.readouterr().out
    assert invoke("T1", "second", "CHANGES") == 0
    assert cli.main(combine) == 1
    assert "CHANGES" in capsys.readouterr().out
    assert calls[1] == "extra-reviewer" and calls[0] != calls[1]
    assert invoke("T1", "second") == 0
    assert cli.main(combine) == 0
    assert any((work / "assignments/T1/reports/archive").rglob("*.md"))
    assert cli.main(combine + ["--commit", "b" * 40]) == 2


def test_automatic_freeze_and_changed_policy(review, monkeypatch):
    work, invoke, calls = review
    assert invoke() == 0
    cfg = work.parents[2] / "sw-factory.yaml"
    cfg.write_text(cfg.read_text().replace("extra-reviewer", "updated-reviewer"))
    assert invoke("T1", "second") == 0
    assert calls[-1] == "extra-reviewer"
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_HOST", "codex")
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 0
    cfg.write_text(cfg.read_text().replace("orchestration:\n", "orchestration:\n  verification: report\n"))
    assert invoke("T1", "second") != 0
    assert len(calls) == 2
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 2


def approve(work, *args):
    return cli.main(["approve", "FEA-9", "spec", "--rev", "1", "--quote", "I approve",
                     "--commit", SHA, "--approver", "Alice", "--project", str(work), *args])


def document(work):
    return cli.main(["panel", "combine", str(work), "--document", "spec", "--revision", "1", "--round", "1"])


def test_document_approval_rejects_stale_panel(review):
    work, invoke, _ = review
    doc = work / "spec.md"
    original = "Status: rev 1 · review\n\nText"
    doc.write_text(original, encoding="utf-8")
    assert invoke("spec") == 0
    assert document(work) == 2
    assert approve(work) == 1
    assert invoke("spec", "second", "CHANGES") == 0
    assert document(work) == 1
    assert approve(work) == 1
    assert invoke("spec", "second") == 0
    assert document(work) == 0
    doc.write_text(original + " edited", encoding="utf-8")
    assert approve(work) == 1
    assert not (work / "approvals").exists()
    doc.write_text(original.replace("review", "passed"), encoding="utf-8")
    peer = work / "reviews/spec-r1-doc-reviewer-b--second.md"
    vote = peer.read_bytes()
    peer.unlink()
    assert approve(work) == 1
    peer.write_bytes(vote)
    assert approve(work) == 0
    assert (work / "approvals/spec-rev1.md").is_file()


def test_changes_need_round_specific_owner_acceptance(review):
    work, invoke, _ = review
    (work / "spec.md").write_text("Status: rev 1\nText")
    cfg = work.parents[2] / "sw-factory.yaml"
    cfg.write_text(cfg.read_text() + "review:\n  max_rounds: 1\n")
    assert invoke("spec") == 0
    assert invoke("spec", "second", "CHANGES") == 0
    assert document(work) == 1
    (work / "reviews/disposition-spec-r1.md").write_text("Owner accepted the remaining issue")
    assert approve(work) == 1
    decision = work / "decisions.md"
    decision.write_text("| D1 | date | Alice: accept unresolved plan r1 | deferred |")
    assert approve(work, "--accept-unresolved", "D1") == 1
    import hashlib
    summary = (work / "reviews/spec-r1-panel.md").read_text(encoding="utf-8")
    digest = hashlib.sha256(summary.encode()).hexdigest()
    decision.write_text(f"| D1 | date | Alice: accept unresolved spec r1 {digest} | deferred |")
    assert approve(work, "--accept-unresolved", "D1") == 0
    assert "CHANGES" in (work / "reviews/spec-r1-panel.md").read_text()


@pytest.mark.parametrize("layout", ["in-repo", "beside", "in-repo-targets"])
def test_reviewed_commit_override_cannot_skip_peer(review, monkeypatch, layout):
    from swfactory.mergegate import GateReport, format_target_commits

    work, invoke, _ = review
    cfg = work.parents[2] / "sw-factory.yaml"
    identity = SHA
    if layout != "in-repo":
        if layout == "beside":
            cfg.write_text(cfg.read_text() + "layout: beside\nproduct_root: ..\n")
        targets = {".": SHA, "sub": "b" * 40}
        from swfactory.targets import TargetState, write_targets
        write_targets(work, [TargetState(name, "work", "main", "0" * 40) for name in targets])
        identity = format_target_commits(targets)
        monkeypatch.setattr(cli, "_reviewed_commit", lambda work: identity)
        monkeypatch.setattr(session_cli, "target_heads", lambda paths, item: targets)
    starts = []
    peer = work / "reviews/T1-r1-correctness--second.md"

    def verify(root, cfg, item, reviewed, spot, **opts):
        starts.append(reviewed)
        if len(starts) == 2:
            peer.unlink()
        return GateReport([], True, reviewed)

    monkeypatch.setattr(cli, "run_gate_beside" if layout != "in-repo" else "run_gate", verify)
    gate = ["gate", "FEA-9", "--project", str(work), "--spot-check", "sample"]
    override = gate + ["--reviewed-commit", identity]
    combine = ["panel", "combine", str(work), "--task", "T1", "--round", "1"]
    assert invoke() == 0
    assert cli.main(combine) == 2
    assert cli.main(override) == 1 and not starts
    assert invoke("T1", "second") == 0
    assert cli.main(combine) == 0
    assert cli.main(gate + ["--reviewed-commit", "b" * 40]) == 1 and not starts
    if layout != "in-repo":
        write_targets(work, [TargetState(".", "work", "main", "0" * 40)])
        assert cli.main(override) == 1 and not starts
        write_targets(work, [TargetState(name, "work", "main", "0" * 40) for name in targets])
    assert cli.main(override) == 0 and starts == [identity]
    report = work / "merge-gate.md"
    report.unlink()
    assert cli.main(gate) == 1 and not report.exists()
    assert cli.main(override) == 1 and len(starts) == 2


def evidence_project(work, monkeypatch, mode="report"):
    cfg = work.parents[2] / "sw-factory.yaml"
    cfg.write_text(cfg.read_text().replace("orchestration:\n", f"orchestration:\n  verification: {mode}\n"))
    monkeypatch.setenv("SW_FACTORY_HOST", "codex")
    monkeypatch.setenv("SW_FACTORY_SESSION", "supervisor")


def test_record_failures_unknowns_and_mismatch(review, monkeypatch):
    from swfactory.evidence import Observation

    work, invoke, calls = review
    evidence_project(work, monkeypatch)
    folder = work / "assignments/T1/r1/lens-correctness--primary"
    assert invoke(fail=True) == 1
    assert json.loads((folder / "attempt-1.json").read_bytes())["status"] == "failed"
    assert invoke(observation=Observation("claude-result", "cmd", "different-model")) == 1
    assert json.loads((folder / "attempt-2.json").read_bytes())["status"] == "mismatch"
    assert not (work / "reviews/T1-r1-correctness.md").exists()
    assert invoke() == 0
    record = json.loads((folder / "attempt-3.json").read_bytes())
    assert record["status"] == "unknown" and record["allowed"]
    assert invoke("T1", "second") == 0
    combine = ["panel", "combine", str(work), "--task", "T1", "--round", "1"]
    assert cli.main(combine) == 0
    (folder / "attempt-3.json").write_text("{}")
    assert cli.main(combine) == 2


def test_host_claim_never_proves_a_field(review, monkeypatch):
    work, invoke, _ = review
    evidence_project(work, monkeypatch)
    assert invoke() == 0
    key = "T1:r1:lens-correctness:second"
    host = ["role", "evidence", "FEA-9", "--assignment", key, "--project", str(work)]
    meta = work.parents[2] / "metadata.json"
    meta.write_text(json.dumps(dict(thread_id="thread", model="extra-reviewer", reasoningEffort="high",
                                    observed_at="2026-12-12T12:30:00Z", secret="ignored")))
    flags = ["--session", "thread", "--metadata", str(meta)]
    assert cli.main(host + ["--phase", "start", *flags]) == 0
    assert cli.main(host + ["--phase", "start", *flags]) == 1
    output = work / "reviews/T1-r1-correctness--second.md"
    output.write_text("VERDICT: PASS")
    assert cli.main(host + ["--phase", "finish", "--session", "wrong"]) != 0
    assert cli.main(host + ["--phase", "finish", *flags]) == 0
    assert cli.main(host + ["--phase", "finish", *flags]) != 0
    record = work / "assignments/T1/r1/lens-correctness--second/attempt-1.json"
    saved = json.loads(record.read_bytes())
    assert saved["source"] == "host-reported" and saved["status"] == "unknown"
    assert "ignored" not in record.read_text()


def test_required_mode_no_dispatch_or_freeze(review, monkeypatch):
    work, invoke, calls = review
    evidence_project(work, monkeypatch, "required")
    assert invoke() == 1 and not calls
    assert not (work / "assignments").exists()


def test_explicit_commit_does_not_override_changed_target(review, monkeypatch):
    work, invoke, _ = review
    assert invoke() == invoke("T1", "second") == 0
    monkeypatch.setattr(cli, "_reviewed_commit", lambda work: "b" * 40)
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1", "--commit", SHA]) == 2
    assert not (work / "reviews/T1-r1-panel.md").exists()


def test_compare_complete_maps():
    from swfactory.assignments import same_revision

    assert same_revision("a@1, b@2", "b@2,a@1")
    assert not same_revision("a@1, b@2", "b@2,a@1,a@1")
    assert not same_revision("a@1, b@2", "b@3,a@1")


def test_report_requires_lead_even_without_ownership(review, capsys, monkeypatch):
    monkeypatch.delenv("SW_FACTORY_SESSION", raising=False)
    work, invoke, calls = review
    cfg = work.parents[2] / "sw-factory.yaml"
    cfg.write_text(cfg.read_text().replace("orchestration:\n", "orchestration:\n  verification: report\n"))
    assert invoke() == 1
    assert "SW_FACTORY_SESSION" in capsys.readouterr().err
    assert not (work / "assignments").exists() and not calls


def test_approved_model_change_keeps_pending_findings(review, capsys):
    from swfactory.roster import aggregate
    from test_roster import BLOCK, CODE, FIXED, vote

    work, _, _ = review
    def freeze(number, *extra):
        return cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", str(number),
                         "--host", "openai", "--author", "openai", "--project", str(work), *extra])

    assert freeze(1) == 0
    old = latest(work, "T1")
    vote(work, old)
    vote(work, old, CODE, "second", BLOCK)
    cfg = work.parents[2] / "sw-factory.yaml"
    cfg.write_text(cfg.read_text().replace("extra-reviewer", "new-reviewer"))
    (work / "decisions.md").write_text("| D2 | today | Alice: change second | new model | |\n")
    assert freeze(2, "--decision", "D2") != 0
    acceptance = re.search(r"change roster T1 r2 [0-9a-f]{64}", capsys.readouterr().err)[0]
    decision = work / "decisions.md"
    decision.write_text(decision.read_text().replace("change second", acceptance))
    assert freeze(2, "--decision", "D2") == 0
    row = latest(work, "T1")
    assert row["change"]["new"][CODE][1]["model"] == "new-reviewer"
    vote(work, row)
    vote(work, row, CODE, "second")
    assert aggregate(work, row, [CODE])[0].verdict == "CHANGES"
    vote(work, row, CODE, "second", FIXED)
    assert aggregate(work, row, [CODE])[0].verdict == "PASS"


def test_real_git_freeze_without_a_target_map(tmp_path, monkeypatch):
    from swfactory.gitutil import run_git

    monkeypatch.delenv("FACTORY_HOME", raising=False)
    run_git(tmp_path, "init", "-q")
    run_git(tmp_path, "-c", "user.name=Example", "-c", "user.email=test@example.org",
            "commit", "--allow-empty", "-qm", "Code")
    head = run_git(tmp_path, "rev-parse", "HEAD")
    work = tmp_path / "sw-factory/work/FEA-2-example"
    work.mkdir(parents=True)
    (tmp_path / "sw-factory.yaml").write_text("project: Demo\norchestration: {}\n")
    (tmp_path / "REVIEW.md").write_text(
        "---\nlenses: [correctness]\ntracks:\n  feature: [correctness]\n---\n## Lens: correctness\n- Test\n")
    assert cli.main(["role", "freeze", "--item", "FEA-2", "--artifact", "T1", "--round", "1", "--host",
                     "openai", "--author", "openai", "--project", str(work)]) == 0
    assert latest(work, "T1")["identity"] == head
    from test_roster import vote
    vote(work, latest(work, "T1"))
    run_git(tmp_path, "-c", "user.name=Example", "-c", "user.email=test@example.org",
            "commit", "--allow-empty", "-qm", "New code")
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 2
    assert not (work / "reviews/T1-r1-panel.md").exists()


def test_lenses_distinguishes_preview_from_frozen_round(review, capsys):
    work, invoke, _ = review
    args = ["panel", "lenses", str(work), "--task", "T1", "--round", "1"]
    assert cli.main(args) == 0
    assert "not frozen" in capsys.readouterr().out
    assert invoke() == 0
    assert cli.main(args) == 0
    output = capsys.readouterr().out
    assert "not frozen" not in output and "correctness" in output
    assert cli.main([*args, "--fresh"]) == 2


def test_concurrent_first_dispatch_uses_winning_freeze(review, monkeypatch):
    work, invoke, calls = review
    original = cli._freeze

    def won_elsewhere(*args):
        original(*args)
        raise FileExistsError("other dispatch saved this round")

    monkeypatch.setattr(cli, "_freeze", won_elsewhere)
    assert invoke() == 0
    assert len(calls) == 1 and latest(work, "T1")["round"] == 1


def test_failed_native_attempt_can_retry_without_output(review, monkeypatch):
    work, invoke, _ = review
    evidence_project(work, monkeypatch)
    assert invoke() == 0
    args = ["role", "evidence", "FEA-9", "--assignment", "T1:r1:lens-correctness:second",
            "--project", str(work), "--session", "thread"]
    output = work / "reviews/T1-r1-correctness--second.md"
    assert cli.main([*args, "--phase", "start"]) == 0
    assert cli.main([*args, "--phase", "finish", "--failed"]) == 0
    record = work / "assignments/T1/r1/lens-correctness--second/attempt-1.json"
    failed = json.loads(record.read_bytes())
    assert failed["status"] == "failed" and not failed["allowed"] and not output.exists()
    assert cli.main([*args, "--phase", "start"]) == 0
    output.write_text("VERDICT: PASS")
    assert cli.main([*args, "--phase", "finish"]) == 0
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 0


def test_invalid_evidence_blocks_retry_and_gate_without_archiving(review, monkeypatch):
    work, invoke, _ = review
    evidence_project(work, monkeypatch)
    assert invoke() == invoke("T1", "second") == 0
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 0
    report = work / "reviews/T1-r1-correctness.md"
    original = report.read_bytes()
    record = work / "assignments/T1/r1/lens-correctness--primary/attempt-1.json"
    record.write_text("{}")
    assert invoke() == 2
    assert report.read_bytes() == original
    assert cli.main(["gate", "FEA-9", "--project", str(work), "--spot-check", "test"]) == 1
    assert not (work / "merge-gate.md").exists()

