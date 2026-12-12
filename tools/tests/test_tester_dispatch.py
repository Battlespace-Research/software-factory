"""A configured command tester runs separately, even after the originating lead hands off."""
import json
import subprocess
from types import SimpleNamespace

import pytest

from swfactory import cli, sessions
from swfactory.assignments import freeze
from swfactory.config import load_project_config
from swfactory.evidence import Observation


@pytest.fixture
def tester(tmp_path, monkeypatch):
    import tempfile
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))
    root = tmp_path / "demo"
    work = root / "sw-factory/work/FEA-1-sample"
    (work / "reviews").mkdir(parents=True)
    config = root / "sw-factory.yaml"
    config.write_text("project: demo\norchestration:\n  failure_review: lens-correctness\n"
                      "  ownership: true\n  verification: report\n", encoding="utf-8")

    def git(*args):
        return subprocess.check_output(["git", "-c", "user.email=demo@example.com", "-c", "user.name=Demo",
                                        "-c", "commit.gpgsign=false", *args], cwd=root, text=True).strip()

    git("init", "-q")
    git("add", "sw-factory.yaml")
    git("commit", "-qm", "Base")
    freeze(work, load_project_config(config), "T1", 1, "openai", "openai", git("rev-parse", "HEAD"),
           ["lens-correctness"])
    session = sessions.Session(root, "FEA-1")
    run = session.acquire("claude", "lead")["run"]
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_RUN", run)
    monkeypatch.setenv("SW_FACTORY_HOST", "claude")
    prompt = tmp_path / "external.md"
    prompt.write_text("Check test_a")
    out = work / "reviews/T1-tester-1.md"
    case = SimpleNamespace(root=root, work=work, prompt=prompt, out=out, calls=[], config=config,
                           session=session, text="RESULT: FAIL\nEXIT CODE: 7\nFAILED test_a\n", thread="fresh")

    def fake(inv, role, text, stage, **opts):
        assert role.role == "tester" and role.vendor == "openai" and inv.sandbox == "workspace-write"
        assert not stage.is_relative_to(root) and text.startswith("Check test_a")
        case.calls.append((role, opts))
        stage.write_text(case.text, encoding="utf-8")
        if hasattr(case, "during"):
            case.during()
        return SimpleNamespace(ok=True, observation=Observation("codex-exec", case.thread))

    monkeypatch.setattr(cli, "run_invocation", fake)
    case.run = lambda *args: cli.main(["role", "run", "tester", "--host", "claude", "--item", "FEA-1",
                                      "--artifact", "T1", "--round", "1", "--attempt", "1",
                                      "--out", str(out), "--prompt", str(prompt), "--project", str(root), *args])
    return case


def test_failure_is_published_and_can_be_assessed(tester):
    assert tester.run() == 0
    role, options = tester.calls[0]
    assert options["capture_evidence"] and not role.fallback_used
    attempt, = tester.work.glob("assignments/T1/r1/tester--*/attempt-1.json")
    evidence = json.loads(attempt.read_bytes())
    assert evidence["status"] == "unknown" and evidence["finish_observation"]["session"] == "fresh"
    assert tester.out.read_bytes().decode().splitlines() == ["RESULT: FAIL", "EXIT CODE: 7", "FAILED test_a"]
    result = tester.out.relative_to(tester.root).as_posix()
    assert cli.main(["assessment", "request", "FEA-1", "--task", "T1", "--kind", "acceptance",
                     "--attempt", "1", "--result", result, "--exit-code", "7", "--failed", "test_a",
                     "--implementer-session", "writer", "--project", str(tester.root)]) == 0
    assert tester.run() != 0 and len(tester.calls) == 1
    assert tester.out.read_text().startswith("RESULT: FAIL")


@pytest.mark.parametrize("bad", ["identity", "round", "prompt", "attempt", "output", "session", "revision", "result"])
def test_no_publication_on_bad_assignment(tester, bad, monkeypatch):
    options = {"round": ["--round", "2"], "prompt": ["--prompt", str(tester.config)],
               "attempt": ["--attempt", "0"], "output": ["--out", str(tester.prompt)]}
    if bad == "identity":
        monkeypatch.setenv("SW_FACTORY_RUN", "stale")
    if bad == "session":
        tester.thread = "lead"
    if bad == "revision":
        tester.during = lambda: (tester.root / "extra.py").write_text("changed")
    if bad == "result":
        tester.text = "no verdict"
    assert tester.run(*options.get(bad, [])) != 0
    assert not tester.out.exists()
    assert len(tester.calls) == int(bad in {"session", "revision", "result"})


def test_explicit_fallback(tester):
    # Explicit fallback must still use the frozen originating assignment.
    tester.text = "RESULT: PASS"
    assert tester.run("--fallback") == 0
    assert tester.calls[0][0].fallback_used
    assert tester.out.read_text() == "RESULT: PASS"


def test_full_gate_retains_failed_run_for_assessment(tester, monkeypatch):
    from swfactory import mergegate
    from swfactory.gitutil import run_git

    head = run_git(tester.root, "rev-parse", "HEAD")
    monkeypatch.setattr(cli, "_reviewed_task", lambda *args: SimpleNamespace(identity=head, exception=None))
    command = "python -c \"print('FAILED first'); print('FAILED second'); raise SystemExit(7)\""

    def gate(repo, cfg, item, reviewed, spot, **options):
        ok, detail = mergegate._run_verify(command, repo, "allow", True, True, "", options.get("capture"))
        return mergegate.GateReport([mergegate.GateCheck("verify-full", ok, detail)], ok, reviewed)

    monkeypatch.setattr(cli, "run_gate", gate)
    assert cli.main(["gate", "FEA-1", "--project", str(tester.root), "--spot-check", "toy"]) == 1
    path = tester.work / "checks/gate-full-1.json"
    record = json.loads(path.read_bytes())
    assert record["failed"] == ["first", "second"] and record["exit_code"] == 7
    assert record["commits"] == {".": head}
    assert (tester.work / "merge-gate.md").read_text(encoding="utf-8").startswith("GATE: FAIL")
    assert cli.main(["assessment", "request", "FEA-1", "--project", str(tester.root),
                     "--task", "gate", "--kind", "full", "--attempt", "1", "--assignment-task", "T1",
                     "--result", record["result"]["path"], "--exit-code", "7", "--failed", "first",
                     "--failed", "second", "--implementer-session", "writer"]) == 0


@pytest.mark.parametrize("mode", ["off", "report"])
def test_native_tester_is_a_guarded_job(tester, mode):
    from swfactory.gitutil import run_git
    config = tester.config
    if mode == "off":
        config.write_text(config.read_text().replace("report", mode))
        subprocess.run(["git", "-c", "user.email=demo@example.com", "-c", "user.name=Demo",
                        "-c", "commit.gpgsign=false", "commit", "-qm", "Update evidence mode",
                        "--", "sw-factory.yaml"], cwd=tester.root, check=True)
    head = run_git(tester.root, "rev-parse", "HEAD")
    freeze(tester.work, load_project_config(config), "T2", 1, "claude", "claude", head,
           ["lens-correctness"])
    key = "T2:r1:tester:tester-1"

    def command(*args):
        return cli.main([*args, "--project", str(tester.root)])

    native = ["role", "evidence", "FEA-1", "--assignment", key, "--session", "tester", "--phase"]
    assert command("session", "begin", "FEA-1", "--assignment", key) == 0
    assert command(*native, "start") == 0
    assert command("session", "release", "FEA-1", "--note", "early") == 1
    reply = tester.root.parent / "reply.md"
    reply.write_text("RESULT: PASS\nobserved marker")
    assert command(*native, "finish", "--session", "other", "--reply", str(reply)) == 1
    reply.write_text("RESULT: FAIL\nFAILED test_missing_status\n")
    assert command(*native, "finish", "--reply", str(reply)) == 1
    assert not (tester.work / "reviews/T2-tester-1.md").exists()
    if mode == "report":
        record = tester.work / "assignments/T2/r1/tester--tester-1/attempt-1.json"
        assert json.loads(record.read_bytes())["status"] == "open"
    reply.write_text("RESULT: PASS\nobserved marker")
    assert command(*native, "finish", "--reply", str(reply)) == 0
    assert command("session", "end", "FEA-1", "--assignment", key) == 0
    assert command("session", "release", "FEA-1", "--note", "complete") == 0
    assert command("session", "acquire", "FEA-1", "--host", "codex", "--session", "successor") == 0
    assert (tester.work / "reviews/T2-tester-1.md").read_bytes() == reply.read_bytes()
    if mode == "report":
        record = json.loads((tester.work / "assignments/T2/r1/tester--tester-1/attempt-1.json").read_bytes())
        assert record["session"] == "tester" and record["run"] and record["allowed"]


def test_failed_tester_needs_actual_exit_code(tester, capsys):
    tester.text = "RESULT: FAIL\nFAILED test_a\n"
    assert tester.run() == 1
    assert not (tester.work / "checks/T1-acceptance-1.json").exists()
    retained, = tester.root.parent.glob("rejected-tester-*.md")
    assert retained.read_text() == tester.text and str(retained) in capsys.readouterr().err
    attempt, = tester.work.glob("assignments/T1/r1/tester--*/attempt-1.json")
    assert json.loads(attempt.read_bytes())["status"] == "failed"


def test_each_failed_gate_command_remains_assessable(tester, monkeypatch):
    from swfactory import assessment_cli, assessments, gate_capture
    from swfactory.locate import find_project
    from swfactory.workitems import find_work_item

    paths = find_project(tester.root)
    item = find_work_item(tester.root, "FEA-1")
    commits = {"lib": "a" * 40, "app": "b" * 40}
    monkeypatch.setattr(assessment_cli, "tested_commits", lambda *_: commits)
    monkeypatch.setattr(assessment_cli, "tested_changes", lambda *_: dict.fromkeys(commits, "clean"))
    checks = gate_capture.FailedChecks(paths, item)
    from swfactory import mergegate
    import sys
    commands = {name: SimpleNamespace(builds="allow", verify_full=(
        f'"{sys.executable}" -c "print(\'FAILED test_a\'); raise SystemExit({code})"'
    )) for name, code in (("app", 7), ("lib", 2))}
    monkeypatch.setattr(mergegate, "target_settings", lambda cfg, name: commands[name])
    results = mergegate._verify_targets(paths, None, ["app", "lib"], True, True, checks.collect)
    assert len(results) == 2 and all(not check.ok for check in results)
    checks.publish()
    assert assessments.pending(tester.work, tester.root) == ["gate-full-1"]
    capture = json.loads((tester.work / "checks/gate-full-1.json").read_bytes())
    assert capture["failed"] == ["group1::test_a", "group2::test_a"]
    result = capture["result"]["path"]
    raw = (tester.root / result).read_text()
    assert "exit 7" in raw and "exit 2" in raw
    args = ["assessment", "request", "FEA-1", "--project", str(tester.root),
            "--task", "gate", "--kind", "full", "--attempt", "1", "--assignment-task", "T1",
            "--result", result, "--exit-code", "7", "--failed", "group2::test_a", "--implementer-session", "writer"]
    assert cli.main(args) == 1
    assert cli.main(args + ["--failed", "group1::test_a"]) == 0


def test_failed_milestone_uses_its_own_capture(tester, monkeypatch):
    from swfactory import gate_capture, review_gate
    from swfactory.locate import find_project

    monkeypatch.setattr(review_gate, "latest_code", lambda _: {"artifact": "M2-T1"})
    item = SimpleNamespace(id="EPIC-2", track="epic", path=tester.work)
    checks = gate_capture.FailedChecks(find_project(tester.root), item, milestone=2)
    checks.collect(3, b"build step crashed")
    checks.publish()
    capture = json.loads((tester.work / "checks/gate-m2-full-1.json").read_bytes())
    assert capture["task"] == "gate-m2" and capture["failed"] == ["verify-full"]
    assert not (tester.work / "checks/gate-full-1.json").exists()


def test_two_failed_tester_commands_keep_both_outputs(tester):
    tester.text = ("RESULT: FAIL\nEXIT CODE: 0\npreparation succeeded\n"
                   "EXIT CODE: 7\nFAILED test_first\nEXIT CODE: 2\nFAILED test_second\n")
    assert tester.run() == 0
    assert tester.out.read_text() == tester.text
    capture = json.loads((tester.work / "checks/T1-acceptance-1.json").read_bytes())
    assert capture["exit_code"] == 7 and capture["failed"] == ["test_first", "test_second"]


@pytest.mark.parametrize("task", ["M2-T1", "T2"])
def test_final_epic_gate_is_distinct_from_milestones(tester, monkeypatch, task):
    from swfactory import gate_capture, review_gate
    from swfactory.locate import find_project
    monkeypatch.setattr(review_gate, "latest_code", lambda _: {"artifact": task})
    item = SimpleNamespace(id="EPIC-2", track="epic", path=tester.work)
    checks = gate_capture.FailedChecks(find_project(tester.root), item)
    checks.collect(3, b"build step crashed")
    checks.publish()
    assert (tester.work / "checks/gate-full-1.json").exists()
    with pytest.raises(sessions.Refused, match="milestone"):
        gate_capture.FailedChecks(find_project(tester.root), item, milestone=3)
