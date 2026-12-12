"""Assessment uses recorded inputs and an independent command. No live provider in tests."""
import json
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from swfactory import assessment_cli, assessments, cli, sessions, workitems
from swfactory.assignments import freeze
from swfactory.config import load_project_config
from swfactory.evidence import Observation
from swfactory.mergegate import GateCheck, GateReport, write_gate_report

SHA = "a" * 40


@pytest.fixture
def case(tmp_path, monkeypatch, capsys):
    root = tmp_path
    work = root / "sw-factory/work/FEA-1-sample"
    reviews = work / "reviews"
    reviews.mkdir(parents=True)
    result = reviews / "failed.log"
    result.write_text("FAILED test_a\nFAILED test_b\n", encoding="utf-8")
    base = root / "sw-factory/baseline/expected-failures.md"
    base.parent.mkdir()
    base.write_text("test_a: one\ntest_b: two\n", encoding="utf-8")
    gate = write_gate_report(work, GateReport([GateCheck("verify", False, "test_a and test_b failed")], False, SHA))
    config = root / "sw-factory.yaml"
    config.write_text("project: demo\norchestration:\n  failure_review: lens-correctness\n"
                      "  ownership: true\n  verification: report\n", encoding="utf-8")
    cfg = load_project_config(config)
    freeze(work, cfg, "T1", 1, "openai", "openai", SHA, ["lens-correctness"])
    monkeypatch.setattr(workitems, "ref_exists", lambda *_: False)
    monkeypatch.setattr(sessions, "run_git", lambda *_: str(root / "mock-common-dir"))
    session = sessions.Session(root, "FEA-1")
    run = session.acquire("claude", "lead")["run"]
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_HOST", "claude")
    monkeypatch.setenv("SW_FACTORY_RUN", run)
    c = SimpleNamespace(root=root, work=work, base=base, log=result, gate=gate, config=config, run=run,
                        task="T1", kind="quick", attempt=1, reviewer="fresh", session=session, commits={".": SHA})
    ref = result.relative_to(root).as_posix()
    c.entries = [{"id": test, "class": "unrelated", "explanation": "same failure at baseline",
                  "next_action": "investigate separately",
                  "evidence": [{"path": ref, "test_id": test},
                               {"path": base.relative_to(root).as_posix(), "lines": [n, n]}]}
                 for n, test in enumerate(["test_a", "test_b"], 1)]

    def invoke(invocation, role, prompt, out_path, **kwargs):
        assert invocation.sandbox == "read-only" and kwargs["capture_evidence"]
        assert role.vendor == getattr(c, "vendor", "claude") and "failed" in prompt
        c.invoked = True
        output = getattr(c, "raw", json.dumps({"entries": c.entries}))
        out_path.write_text(output + "\n<!-- factory: sample -->\n", encoding="utf-8")
        if hasattr(c, "during"):
            c.during()
        if role.vendor == "openai":
            return SimpleNamespace(ok=True, observation=Observation("codex-exec", c.reviewer))
        return SimpleNamespace(ok=True, observation=Observation(
            "claude-result", c.reviewer, getattr(c, "observed_model", role.model)))

    monkeypatch.setattr(assessment_cli, "run_invocation", invoke)
    monkeypatch.setattr(assessment_cli, "tested_commits", lambda *_: c.commits.copy())

    c.changes = {".": "clean"}
    monkeypatch.setattr(assessment_cli, "tested_changes", lambda *_: c.changes.copy(), raising=False)

    def command(action, *more, expected=0, failed=("test_a", "test_b"), seed=True, reason=None):
        args = ["assessment", action, "FEA-1", "--project", str(root)]
        if action != "pending":
            args += ["--task", c.task, "--kind", c.kind, "--attempt", str(c.attempt)]
        if action == "request":
            values = {"--result": ref, "--exit-code": "1", "--implementer-session": "writer"}
            if c.kind == "full":
                values["--assignment-task"] = "T1"
            values.update(zip(more[::2], more[1::2]))
            for k, v in values.items():
                args.extend([k, v])
            for test in failed:
                args.extend(["--failed", test])
            if seed:
                # Seed the capture receipt for unit cases. Process tests use the actual capture command.
                item = SimpleNamespace(path=work, id="FEA-1", track="feature")
                stem = assessments.key(item.track, c.task, c.kind, c.attempt)
                location = assessments.capture_path(work, stem)
                if not location.exists():
                    captured = values["--result"] if values["--result"].endswith(".log") else ref
                    assessments.save_capture(root, item, stem, captured, 1, ["test_a", "test_b"],
                                             c.commits.copy(), c.changes.copy())
        else:
            if action == "record":
                args += ["--input", str(c.proposal)]
            args.extend(more)
        code = cli.main(args)
        output = capsys.readouterr()
        assert code == expected, output.err
        if reason:
            assert reason in output.err
        if code == 0 or action == "capture" and output.out:
            value = json.loads(output.out)
            if action == "run":
                c.proposal = Path(value["input"])
            return value

    c.command = command
    return c


def test_assessment_cannot_turn_failure_into_pass(case):
    originals = {path: path.read_bytes() for path in (case.log, case.gate, case.base)}
    case.command("request")
    assert case.command("pending")["pending"]
    case.command("run")
    recorded = Path(case.command("record")["assessment"])
    assert recorded.name == "T1-quick-1-assessment.json"
    saved = json.loads(recorded.read_bytes())
    assert saved["entries"] == case.entries and saved["exit_code"] == 1
    assert case.gate.read_text(encoding="utf-8").startswith("GATE: FAIL")
    assert saved["reviewer"]["session"] == "fresh"
    assert {path: path.read_bytes() for path in originals} == originals
    assert not case.command("pending")["pending"]
    case.command("record", expected=1)


@pytest.mark.parametrize(("task", "kind"), [("T1", "quick"), ("T1", "acceptance"), ("gate", "full")])
@pytest.mark.parametrize("classification", ["regression", "environment", "unrelated", "inconclusive"])
def test_triggers_and_classifications(case, task, kind, classification):
    case.task, case.kind = task, kind
    for entry in case.entries:
        entry["class"] = classification
    case.command("request")
    case.command("run")
    assert Path(case.command("record")["assessment"]).name == f"{task}-{kind}-1-assessment.json"


@pytest.mark.parametrize("problem", ["empty", "uncovered", "duplicate", "invalid", "missing", "path", "id",
                                     "range", "wrong-test", "other-file", "bad-json", "conflict", "self"])
def test_invalid_assessment_pending(case, problem):
    e = case.entries[0]
    if problem == "empty":
        case.entries.clear()
    elif problem == "uncovered":
        case.entries.pop()
    elif problem == "duplicate":
        case.entries.append(e)
    elif problem == "invalid":
        e["class"] = "passing"
    elif problem == "missing":
        del e["next_action"]
    elif problem == "path":
        e["evidence"][0]["path"] = "../escape.md"
    elif problem == "id":
        e["evidence"][0]["test_id"] = "not-a-test"
    elif problem == "range":
        e["evidence"][1]["lines"] = [2, 3]
    elif problem == "wrong-test":
        e["evidence"][1]["lines"] = [2, 2]
    elif problem == "other-file":
        e["evidence"][0]["path"] = case.gate.relative_to(case.root).as_posix()
    elif problem == "bad-json":
        case.raw = "not JSON"
    elif problem == "conflict":
        case.reviewer = "writer"
    else:
        case.reviewer = "lead"
    case.command("request")
    case.command("run", expected=1)
    assert case.command("pending")["pending"]


@pytest.mark.parametrize("field", ["item", "run", "session", "grant", "kind", "task", "attempt", "commits",
                                   "failed", "result", "reviewer", "baseline", "policy", "output"])
def test_late_assessment(case, field, monkeypatch):
    case.command("request")
    case.command("run")
    original = case.proposal.read_bytes()
    if field == "session":
        monkeypatch.setenv("SW_FACTORY_SESSION", "not-the-lead")
    elif field == "run":
        monkeypatch.setenv("SW_FACTORY_RUN", "revoked")
    elif field == "grant":
        worker = case.session.register("helper", "other", lambda _: dict(output=str(case.log)))
        monkeypatch.setenv("SW_FACTORY_SESSION", "helper")
        monkeypatch.setenv("SW_FACTORY_RUN", worker["run"])
    elif field == "result":
        case.log.write_text("test_a test_b changed", encoding="utf-8")
    elif field == "baseline":
        case.base.write_text("changed", encoding="utf-8")
    elif field == "commits":
        case.commits["."] = "b" * 40
    elif field == "policy":
        case.config.write_text(case.config.read_text().replace("report", "off"), encoding="utf-8")
    elif field == "output":
        new = case.proposal.with_name("moved.json")
        new.write_bytes(case.proposal.read_bytes())
        case.proposal = new
    elif field == "reviewer":
        receipt = case.work / "reviews/T1-quick-1-dispatch.json"
        receipt.write_text(json.dumps({**assessments.read(receipt), "session": "swapped"}))
    else:
        source = assessments.capture_path(case.work, "T1-quick-1")
        captured = assessments.read(source)
        assert field in captured
        captured[field] = ["test_a"] if field == "failed" else "different"
        captured.pop("digest")
        captured["digest"] = assessments.digest(captured)
        source.write_text(json.dumps(captured))
    reason = "capture" if field in {"item", "kind", "task", "attempt", "failed"} else None
    case.command("record", expected=1, reason=reason)
    assert case.proposal.read_bytes() == original
    assert case.command("pending")["pending"]


def test_late_during_dispatch(case):
    case.command("request")
    case.during = lambda: case.log.write_text("changed", encoding="utf-8")
    case.command("run", expected=1)
    assert case.command("pending")["pending"]


def test_wrong_vendor_never_dispatched(case):
    case.config.write_text(case.config.read_text().replace("lens-correctness", "lens-spec"), encoding="utf-8")
    case.command("request", expected=1, reason="independent read-only reviewer")
    assert not hasattr(case, "invoked") and not list(case.work.rglob("*-failure.json"))
    assert case.command("pending")["pending"] == ["T1-quick-1"]
    case.task = "T2"
    case.command("request", "--author", "openai", expected=1, reason="independent read-only reviewer")
    assert not (case.work / "assignments/T2/implementation.json").exists()
    case.config.write_text(case.config.read_text().replace("lens-spec", "lens-correctness"))
    case.command("request", "--author", "openai")


def test_milestone_and_invalid_task_names():
    assert assessments.key("epic", "gate-m10", "full", 1) == "gate-m10-full-1"
    for task, kind in [("gate-m0", "full"), ("gate", "quick"), ("../../x", "quick"), ("T1", "full")]:
        with pytest.raises(ValueError):
            assessments.key("epic", task, kind, 1)
    with pytest.raises(ValueError):
        assessments.key("feature", "gate-m1", "full", 1)


def test_new_attempt_supersedes_old(case):
    case.command("request")
    case.command("run")
    case.attempt = 2
    case.command("request")
    assert case.command("pending")["pending"] == ["T1-quick-2"]
    case.attempt = 1
    case.command("record", expected=1)


def test_saved_base_result_and_commit(case, history):
    path = case.work / "reviews/base.log"
    sha = history.base
    path.write_text("test_a failed\ntest_b failed\ncommit " + sha, encoding="utf-8")
    relative = path.relative_to(case.root).as_posix()
    case.command("request", "--baseline", relative, "--base-commit", "c" * 40, expected=1)
    case.command("request", "--baseline", relative, "--base-commit", sha)
    for entry in case.entries:
        entry["evidence"][1]["path"] = relative
    case.command("run")
    case.command("record")


def test_malformed_assessment_stays_pending(case):
    case.command("request")
    (case.work / "reviews/T1-quick-1-assessment.json").write_text("{}", encoding="utf-8")
    assert case.command("pending")["pending"] == ["T1-quick-1"]


def test_managed_output_cannot_overwrite_input(case):
    future = case.work / "reviews/T1-quick-1-proposal.json"
    future.write_bytes(case.log.read_bytes())
    case.command("request", "--result", future.relative_to(case.root).as_posix(), expected=1)
    assert future.read_bytes() == case.log.read_bytes()


def test_rejected_execution_cannot_reuse_a_session(case):
    case.command("request")
    case.raw = "{}"
    case.command("run", expected=1)
    del case.raw
    case.command("run", expected=1)
    case.reviewer = "brand-new"
    case.command("run")
    case.command("record")


def test_beside_checks_every_target(case, monkeypatch):
    case.config.write_text(case.config.read_text() + "\nlayout: beside\n", encoding="utf-8")
    case.commits = {"app": SHA, "api": "b" * 40}
    case.changes = {"app": "clean", "api": "clean"}
    case.command("request")
    case.command("run")
    case.commits["api"] = "c" * 40
    case.command("record", expected=1)


def test_off_omits_evidence_but_still_demands_new_session(case):
    case.config.write_text(case.config.read_text().replace("report", "off"), encoding="utf-8")
    cfg = load_project_config(case.config)
    freeze(case.work, cfg, "T2", 1, "openai", "openai", SHA, ["lens-correctness"])
    case.task = "T2"
    case.command("request", "--assignment-task", "T2")
    case.reviewer = None
    case.command("run", expected=1)
    case.reviewer = "unique"
    case.command("run")
    case.command("record")
    assert not list((case.work / "assignments/T2").rglob("attempt-*.json"))


def test_approval_cannot_be_dispatched_as_a_result(case):
    directory = case.work / "approvals"
    directory.mkdir()
    approval = directory / "spec-rev3.md"
    approval.write_bytes(case.log.read_bytes())
    case.command("request", "--result", approval.relative_to(case.root).as_posix(), expected=1)


def test_malformed_json_exit_one(case):
    case.command("request")
    case.command("run")
    case.proposal.write_bytes(b"{bad input")
    case.command("record", expected=1)
    assert case.command("pending")["pending"]


def test_missing_opt_in_and_ownership_disabled(case):
    case.config.write_text("project: demo\n", encoding="utf-8")
    case.command("request", expected=1)
    case.config.write_text("project: demo\norchestration:\n  failure_review: lens-correctness\n"
                           "  verification: report\n", encoding="utf-8")
    case.command("request")
    case.command("run")
    case.command("record")




def test_wrong_model_cannot_publish_even_a_proposal(case):
    case.command("request")
    case.observed_model = "wrong-model"
    case.command("run", expected=1)
    assert not list((case.work / "reviews").glob("*-proposal.json"))
    assert case.command("pending")["pending"]


def test_verification_required_blocks_before_dispatch(case):
    case.command("request")
    case.config.write_text(case.config.read_text().replace("report", "required"))
    case.command("run", expected=1)
    assert not hasattr(case, "invoked")
    assert case.command("pending")["pending"]


def test_unowned_lead_session_checked_at_publication(case, monkeypatch):
    case.config.write_text(case.config.read_text().replace("ownership: true", "ownership: false"))
    case.command("request")
    case.during = lambda: monkeypatch.setenv("SW_FACTORY_SESSION", "different")
    case.command("run", expected=1)
    assert not list((case.work / "reviews").glob("*-proposal.json"))
    assert case.command("pending")["pending"]


def test_reverse_author_uses_fresh_command_outside_the_panel(case):
    cfg = load_project_config(case.config)
    freeze(case.work, cfg, "T2", 1, "claude", "claude", SHA, ["lens-spec"])
    case.task, case.vendor = "T2", "openai"
    case.command("request", "--assignment-task", "T2")
    case.command("run")
    final = json.loads(Path(case.command("record")["assessment"]).read_bytes())
    assert final["author"] == "claude" and final["reviewer"]["vendor"] == "openai"


def test_deleted_evidence_blocks_recording(case):
    case.command("request")
    case.command("run")
    next((case.work / "assignments").rglob("attempt-1.json")).unlink()
    case.command("record", expected=1)
    assert case.command("pending")["pending"]


def test_milestone_failure_uses_its_own_implementing_task(case):
    args = SimpleNamespace(kind="full", task="gate-m2", attempt=1, assignment_task="M1-T1",
                           exit_code=1, implementer_session="writer", failed=["test_a", "test_b"],
                           result=case.log.relative_to(case.root).as_posix(), baseline=None, base_commit=None)
    item = SimpleNamespace(track="epic", id="EPIC-1", path=case.work)
    row = freeze(case.work, load_project_config(case.config), "M2-T1", 1, "openai", "openai", SHA, ["lens-spec"])
    assessments.save_capture(case.root, item, "gate-m2-full-1", args.result, 1, args.failed, case.commits, case.changes)
    with pytest.raises(sessions.Refused, match="milestone"):
        assessments.note_failure(case.root, item, args, dict(row, artifact="M1-T1"),
                                 case.commits, case.changes, "lens-correctness")
    args.assignment_task = "M2-T1"
    failure = assessments.note_failure(case.root, item, args, row, case.commits, case.changes, "lens-correctness")
    assert failure.name == "gate-m2-full-1-failure.json"


def test_changed_evidence_after_recording_is_visible(case):
    case.command("request")
    case.command("run")
    case.command("record")
    case.log.write_text("altered")
    assert case.command("pending")["pending"] == ["T1-quick-1"]


def test_first_quick_before_any_panel_freezes_implementer_and_team(case):
    from swfactory.assignments import latest, recover_author

    case.task = "T2"
    log = case.log.with_name("T2-quick-1.log")
    log.write_bytes(case.log.read_bytes())
    relative = log.relative_to(case.root).as_posix()
    case.command("request", "--assignment-task", "T2", "--author", "openai", "--result", relative)
    for entry in case.entries:
        entry["evidence"][0]["path"] = relative
    snapshot = case.work / "assignments/T2/implementation.json"
    saved = json.loads(snapshot.read_bytes())
    assert saved["author"] == "openai" and saved["roster"] == {}
    assert latest(case.work, "T2") is None
    assert recover_author(case.work, load_project_config(case.config), "T2") == ("openai", False)
    case.command("run")
    case.command("record")
    cfg = load_project_config(case.config)
    cfg.orchestration["profiles"]["codex"] = {"lead": {"model": "replacement", "effort": "low"}}
    with pytest.raises(ValueError, match="conflicts"):
        freeze(case.work, cfg, "T2", 1, "claude", "claude", SHA, ["lens-correctness"])
    first = freeze(case.work, cfg, "T2", 1, "claude", None, "b" * 40, ["lens-correctness"])
    assert first["round"] == 1 and first["author"] == "openai" and first["policy"] == saved["policy"]
    assert not case.command("pending")["pending"]


def test_unattributed_first_quick_creates_no_assignment(case):
    case.task = "T2"
    case.command("request", "--assignment-task", "T2", expected=1)
    assert not (case.work / "assignments/T2").exists()


def test_invalid_first_quick_does_not_reserve_a_team(case):
    case.task = "T2"
    case.command("request", "--assignment-task", "T2", "--author", "openai", "--exit-code", "0", expected=1)
    assert not (case.work / "assignments/T2").exists()


def test_first_quick_respects_old_ambiguous_attribution(case):
    case.task = "T2"
    (case.work / "reviews/T2-r1-spec.md").write_text("legacy")
    args = ["--assignment-task", "T2", "--author", "openai"]
    case.command("request", *args, expected=1)
    case.config.write_text(case.config.read_text() + "approvers: [owner]\n")
    (case.work / "decisions.md").write_text("| D1 | today | owner: author T2 openai | prior work | |")
    case.command("request", *args, "--decision", "D1")
    case.command("run")
    case.command("record")
    assert not case.command("pending")["pending"]


def test_existing_implementation_rejects_new_author(case):
    case.command("request", "--author", "claude", expected=1)
    assert case.command("pending")["pending"] == ["T1-quick-1"]


def test_in_repo_failure_tracks_each_recorded_target(tmp_path, monkeypatch):
    paths = SimpleNamespace(layout="in-repo", root=tmp_path)
    commits = {"app": SHA, "api": "b" * 40}
    monkeypatch.setattr(assessment_cli, "target_heads", lambda *_: commits.copy())
    monkeypatch.setattr(assessment_cli, "run_git", lambda *_: "c" * 40)
    assert assessment_cli.tested_commits(paths, object()) == commits




def capture(case, body, expected=1):
    rel = (case.work / "reviews/test-run.log").relative_to(case.root).as_posix()
    return rel, case.command("capture", "--result", rel, "--check", sys.executable, "-c", body, expected=expected)


def test_captured_attempt_is_authoritative(case):
    rel, evidence = capture(case, "print('FAILED test_a'); print('FAIL: test_b reason'); quit(1)")
    assert evidence["failed"] == ["test_a", "test_b"] and evidence["commits"] == case.commits
    case.command("request", "--result", rel, failed=("test_a",), seed=False, expected=1)
    case.command("request", "--result", rel, "--exit-code", "2", seed=False, expected=1)
    case.commits["."] = "b" * 40
    case.command("request", "--result", rel, seed=False, expected=1)
    case.commits["."] = SHA
    case.command("request", "--result", rel, seed=False)


def test_runner_supplied_inventory_for_arbitrary_logs(case):
    body = """import os, json
from pathlib import Path
print('test_a and test_b unavailable')
Path(os.environ['SW_FACTORY_FAILURES_FILE']).write_text(json.dumps(['test_a','test_b']))
raise SystemExit(7)
"""
    rel, evidence = capture(case, body, 7)
    assert evidence["exit_code"] == 7
    case.command("request", "--result", rel, "--exit-code", "7", seed=False)


def test_uncaptured_log_is_refused(case):
    case.command("request", seed=False, expected=1, reason="capture")


def test_uncommitted_changes_make_an_assessment_stale(case):
    case.changes["."] = "uncommitted"
    case.command("request")
    case.command("run")
    case.changes["."] = "different"
    case.command("record", expected=1)


def test_unrelated_profile_edit_does_not_replace_the_saved_reviewer(case):
    case.command("request")
    case.config.write_text(case.config.read_text() + "  profiles:\n    codex:\n      lead: {model: other, effort: high}\n")
    case.command("run")
    case.command("record")


@pytest.mark.parametrize("text", ["PASSED test_a\nPASSED test_b\ncommit {sha}", "FAILED test_a\nmentioned {sha}"])
def test_nonmatching_base_result(case, text):
    sha = "b" * 40
    base = case.work / "reviews/base.log"
    base.write_text(text.format(sha=sha))
    case.command("request", "--baseline", base.relative_to(case.root).as_posix(), "--base-commit", sha, expected=1)


@pytest.mark.parametrize("option", ["--result", "--baseline"])
@pytest.mark.parametrize("path", ["../outside", "/absolute", "C:x"])
def test_refuse_escaping_sources(case, option, path):
    extras = ["--base-commit", "b" * 40] if option == "--baseline" else []
    case.command("request", option, path, *extras, expected=1)


def test_wide_character_logs(case):
    case.log.write_text("FAILED test_a\nFAILED test_b\n", encoding="utf-16")
    case.command("request")
    case.command("run")
    case.command("record")


def test_retry_after_stale_dispatch_preserves_old_evidence(case):
    case.command("request")
    case.during = lambda: case.changes.update({".": "changed"})
    case.command("run", expected=1)
    assert assessments.read(next(case.work.rglob("attempt-1.json")))["status"] == "open"
    del case.during
    case.changes["."] = "clean"
    case.command("run")
    case.command("record")


def test_earlier_quick_log_alone_does_not_imply_prior_reviews(case):
    case.task, case.attempt = "T2", 2
    (case.work / "reviews/T2-quick-1.log").write_text("failed")
    case.command("request", "--author", "openai")



def test_execution_session_must_match_the_answer(case):
    case.command("request")
    case.command("run")
    path = next(case.work.rglob("attempt-1.json"))
    attempt = assessments.read(path)
    attempt["finish_observation"]["session"] = "different"
    attempt.pop("digest")
    attempt["digest"] = assessments.digest(attempt)
    path.write_text(json.dumps(attempt))
    case.command("record", expected=1, reason="lacks evidence")


def test_only_failed_base_ids_are_eligible(case, history):
    sha = history.base
    base = case.work / "reviews/base.log"
    base.write_text("FAILED test_a\nPASSED test_b\nBase commit " + sha)
    rel = base.relative_to(case.root).as_posix()
    case.command("request", "--baseline", rel, "--base-commit", sha)
    for entry in case.entries:
        entry["evidence"][1]["path"] = rel
    case.command("run", expected=1)
    assert case.command("pending")["pending"] == ["T1-quick-1"]


def test_dirty_state_observes_content_of_tracked_and_new_files(tmp_path, monkeypatch):
    paths = SimpleNamespace(root=tmp_path, records=tmp_path)
    changes = {"diff": "edit one", "--no-optional-locks": " M file", "ls-files": "new.txt\0"}
    monkeypatch.setattr(assessment_cli, "run_git", lambda path, *args: changes[args[0]])
    added = tmp_path / "new.txt"
    added.write_text("first")
    one = assessment_cli.tested_changes(paths, {".": SHA})
    added.write_text("second")
    two = assessment_cli.tested_changes(paths, {".": SHA})
    changes["diff"] = "edit two"
    three = assessment_cli.tested_changes(paths, {".": SHA})
    assert one != two and two != three



@pytest.fixture
def history(case, isolated_git_config):
    """Two divergent branches in a disposable real product repository."""
    def git(*args):
        return subprocess.run(["git", "-c", "user.name=Test", "-c", "user.email=test@example.invalid", *args],
                              cwd=case.root, check=True, text=True, capture_output=True).stdout.strip()

    git("init", "-q", "-b", "main")
    git("commit", "--allow-empty", "-m", "base")
    base = git("rev-parse", "HEAD")
    git("switch", "-c", "unrelated")
    git("commit", "--allow-empty", "-m", "different branch")
    other = git("rev-parse", "HEAD")
    git("switch", "-c", "work", "main")
    git("commit", "--allow-empty", "-m", "tested")
    case.commits["."] = git("rev-parse", "HEAD")
    return SimpleNamespace(base=base, other=other)


def test_baseline_must_belong_to_the_target_history(case, history):
    path = case.work / "reviews/base.log"
    relative = path.relative_to(case.root).as_posix()
    for sha in (history.other, "f" * 40):
        path.write_text(f"Base commit {sha}\nFAILED test_a\nFAILED test_b")
        case.command("request", "--baseline", relative, "--base-commit", sha, expected=1)
    (case.work / "targets.yaml").write_text(
        f"- path: .\n  branch: work\n  base: main\n  start: {history.base}\n")
    path.write_text(f"Base commit {history.base}\nFAILED test_a\nFAILED test_b")
    case.command("request", "--baseline", relative, "--base-commit", history.base)


def test_parameterized_failures_keep_complete_ids(case):
    names = ["test_value[red pen]", "test_value[red book]"]
    script = "print('FAILED test_value[red pen] - a');print('FAILED test_value[red book] - b');quit(1)"
    rel, result = capture(case, script)
    assert result["failed"] == names
    case.command("request", "--result", rel, failed=names[:1], seed=False, expected=1)
    case.command("request", "--result", rel, failed=names, seed=False)
    case.entries = [dict(case.entries[0], id=name, evidence=[dict(path=rel, test_id=name)]) for name in names]
    case.command("run")
    case.command("record")


@pytest.mark.parametrize("body", ["quit(6)", "print('compiler unavailable');quit(6)"])
def test_no_failure_marker_still_records_a_citable_stage(case, body):
    rel, result = capture(case, body, 6)
    assert result["failed"] == ["quick"] and result["exit_code"] == 6
    assert case.command("pending")["pending"] == ["T1-quick-1"]
    case.command("request", "--result", rel, "--exit-code", "6", failed=["quick"], seed=False)
    case.entries = [dict(case.entries[0], id="quick", evidence=[dict(path=rel, test_id="quick")])]
    case.command("run", expected=1)
    case.reviewer = "another"
    inventory = Path(result["capture"]).relative_to(case.root).as_posix()
    case.entries[0]["evidence"][0]["path"] = inventory
    case.command("run")
    case.command("record")


def test_empty_log_cannot_prove_inventory_only_id(case):
    script = "import os;open(os.environ['SW_FACTORY_FAILURES_FILE'],'w').write('[\"test_a\"]');quit(1)"
    rel, result = capture(case, script)
    assert result["failed"] == ["test_a"]
    case.command("request", "--result", rel, failed=["test_a"], seed=False)
    case.entries = [dict(case.entries[0], evidence=[dict(path=rel, test_id="test_a")])]
    case.command("run", expected=1)
    assert case.command("pending")["pending"]


def test_metadata_timestamp_refresh_is_not_a_transfer(case, monkeypatch):
    from swfactory.roles import profile_table
    binding = profile_table(load_project_config(case.config), "claude").roles["author"].bindings["claude"]
    metadata = case.root / "metadata.json"
    monkeypatch.setenv("SW_FACTORY_LEAD_METADATA", str(metadata))

    def observe(second):
        metadata.write_text(json.dumps(dict(thread_id="lead", model=binding.model, reasoningEffort=binding.effort,
                                            observed_at=f"2026-12-12T17:30:{second:02d}Z")))

    observe(0)
    case.command("request")
    case.during = lambda: observe(1)
    case.command("run")
    observe(2)
    case.command("record")


def test_late_completion_after_recovery_cannot_mutate_evidence(case):
    case.command("request")
    snapshot = {}

    def state():
        return {p: p.read_bytes() for p in case.root.rglob("*") if p.is_file()}

    def take_over():
        case.session.recover(case.run, True, True, "recovery")
        case.session.acquire("codex", "successor")
        snapshot.update(state())

    case.during = take_over
    case.command("run", expected=1)
    assert state() == snapshot


def test_combined_target_failures_must_all_be_cited(case):
    item = SimpleNamespace(path=case.work, id="FEA-1", track="feature")
    case.kind, case.task = "full", "gate"
    case.log.write_text("FAILED test_a\nFAILED test_a\n")
    ids = {"app::test_a": "app", "group2::test_a": ["other", "lib"]}
    case.commits = {key: str(n) * 40 for n, key in enumerate(("app", "other", "lib"), 1)}
    case.changes = {key: "clean" for key in case.commits}
    rel = case.log.relative_to(case.root).as_posix()
    assessments.save_capture(case.root, item, "gate-full-1", rel, 1, list(ids), case.commits, case.changes, targets=ids)
    case.command("request", seed=False, failed=list(ids)[:1], expected=1)
    case.command("request", seed=False, failed=list(ids))
    inventory = assessments.capture_path(case.work, "gate-full-1").relative_to(case.root).as_posix()
    case.entries = [dict(case.entries[0], id=name, evidence=[dict(path=inventory, test_id=name)]) for name in ids]
    case.command("run")
    case.command("record")


def test_multitarget_baseline_cannot_clear_another_group(case, history):
    item = SimpleNamespace(path=case.work, id="FEA-1", track="feature")
    case.kind, case.task = "full", "gate"
    case.commits["lib"] = "a" * 40
    case.changes["lib"] = "clean"
    ids = {"group1::test_a": ["."], "group2::test_b": ["lib"]}
    rel = case.log.relative_to(case.root).as_posix()
    assessments.save_capture(case.root, item, "gate-full-1", rel, 1, list(ids), case.commits, case.changes, targets=ids)
    baseline = case.work / "reviews/base.log"
    baseline.write_text(f"Base commit {history.base}\nFAILED test_a\nFAILED test_b")
    ref = baseline.relative_to(case.root).as_posix()
    options = ["--baseline", ref, "--base-commit", history.base]
    case.command("request", *options, seed=False, failed=list(ids), expected=1)
    case.command("request", *options, "--baseline-target", ".", seed=False, failed=list(ids))
    case.entries = [dict(case.entries[0], id=name, evidence=[dict(path=ref, test_id=name)]) for name in ids]
    case.command("run", expected=1, reason="cited baseline")
    case.reviewer = "other"
    inventory = assessments.capture_path(case.work, "gate-full-1").relative_to(case.root).as_posix()
    case.entries[1]["evidence"][0]["path"] = inventory
    case.command("run")
    case.command("record")


def test_single_command_keeps_pytest_file_prefix(case, history):
    item = SimpleNamespace(path=case.work, id="FEA-1", track="feature")
    name = "suite.py::test_value[red pen]"
    case.log.write_text("FAILED " + name)
    rel = case.log.relative_to(case.root).as_posix()
    assessments.save_capture(case.root, item, "T1-quick-1", rel, 1, [name], case.commits, case.changes,
                             targets={name: ["."]})
    baseline = case.work / "reviews/base.log"
    baseline.write_text(f"Base commit {history.base}\nFAILED {name}")
    ref = baseline.relative_to(case.root).as_posix()
    case.command("request", "--baseline", ref, "--base-commit", history.base, failed=[name], seed=False)
    case.entries = [dict(case.entries[0], id=name, evidence=[dict(path=ref, test_id=name)])]
    case.command("run")
    case.command("record")


@pytest.mark.parametrize("payload", ["null", "{}", "[]", '["a","a"]', '[""]', "[5]", "{bad"])
def test_bad_runner_inventory_does_not_consume_the_attempt(case, payload):
    script = ("from pathlib import Path;import os;print('FAILED raw');"
              f"Path(os.environ['SW_FACTORY_FAILURES_FILE']).write_text({payload!r});quit(7)")
    rel, result = capture(case, script)
    assert result is None and not (case.root / rel).exists()
    assert not assessments.capture_path(case.work, "T1-quick-1").exists()


def test_runner_inventory_overrides_marker_guess(case):
    script = """import os
from pathlib import Path
print("FAIL\\tpkg\\t0.012s")
print("Error: boom")
print("ERROR    root:mod.py:12 logging")
print("FAILED library-internal")
Path(os.environ["SW_FACTORY_FAILURES_FILE"]).write_text('["actual[test value]"]')
quit(7)
"""
    _, result = capture(case, script, 7)
    assert result["failed"] == ["actual[test value]"]


def test_incidental_log_lines_are_not_recognized_failures():
    raw = b"FAIL\tpkg\t0.12s\nError: boom\nERROR    root:mod.py:12 logging\n"
    assert assessments.failure_ids(raw) == []


def test_missing_executable_names_the_command_and_releases_attempt(case):
    rel = (case.work / "reviews/missing.log").relative_to(case.root).as_posix()
    case.command("capture", "--result", rel, "--check", str(case.root / "missing-command"),
                 expected=1, reason="missing-command")
    assert not (case.root / rel).exists()
    assert not assessments.capture_path(case.work, "T1-quick-1").exists()
