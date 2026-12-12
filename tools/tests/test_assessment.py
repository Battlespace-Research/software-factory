"""Assessment uses recorded inputs and an independent command. No live provider in tests."""
import json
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
        assert role.vendor == getattr(c, "vendor", "claude") and "test_a" in prompt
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

    def command(action, *more, expected=0):
        args = ["assessment", action, "FEA-1", "--project", str(root)]
        if action != "pending":
            args += ["--task", c.task, "--kind", c.kind, "--attempt", str(c.attempt)]
        if action == "request":
            args += ["--result", ref, "--exit-code", "1", "--failed", "test_a", "--failed", "test_b",
                     "--implementer-session", "writer", "--assignment-task", "T1"]
        if action == "record":
            args += ["--input", str(c.proposal)]
        code = cli.main(args + list(more))
        output = capsys.readouterr()
        assert code == expected, output.err
        if code == 0:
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
    else:
        proposal = json.loads(case.proposal.read_bytes())
        proposal[field] = "changed"
        case.proposal.write_text(json.dumps(proposal), encoding="utf-8")
    case.command("record", expected=1)
    assert case.command("pending")["pending"]


def test_late_during_dispatch(case):
    case.command("request")
    case.during = lambda: case.log.write_text("changed", encoding="utf-8")
    case.command("run", expected=1)
    assert case.command("pending")["pending"]


def test_wrong_vendor_never_dispatched(case):
    case.config.write_text(case.config.read_text().replace("lens-correctness", "lens-spec"), encoding="utf-8")
    case.command("request")
    case.command("run", expected=1)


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
    case.attempt = 1
    case.command("record", expected=1)


def test_saved_base_result_and_commit(case):
    path = case.work / "reviews/base.log"
    sha = "b" * 40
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
    row = dict(author="openai", artifact=args.assignment_task, digest="abc", round=1)
    with pytest.raises(sessions.Refused, match="milestone"):
        assessments.note_failure(case.root, item, args, row, case.commits, "lens-correctness")
    row["artifact"] = args.assignment_task = "M2-T1"
    failure = assessments.note_failure(case.root, item, args, row, case.commits, "lens-correctness")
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
    (case.work / "decisions.md").write_text("| D1 | today | owner: openai responsible | prior work | |")
    case.command("request", *args, "--decision", "D1")
    case.command("run")
    case.command("record")
    assert not case.command("pending")["pending"]


def test_existing_implementation_rejects_new_author(case):
    case.command("request", "--author", "claude", expected=1)
    assert not case.command("pending")["pending"]


def test_in_repo_failure_tracks_each_recorded_target(tmp_path, monkeypatch):
    paths = SimpleNamespace(layout="in-repo", root=tmp_path)
    commits = {"app": SHA, "api": "b" * 40}
    monkeypatch.setattr(assessment_cli, "target_heads", lambda *_: commits.copy())
    monkeypatch.setattr(assessment_cli, "run_git", lambda *_: "c" * 40)
    assert assessment_cli.tested_commits(paths, object()) == commits

