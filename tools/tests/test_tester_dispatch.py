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
                           session=session, text="RESULT: FAIL\nFAILED test_a\n", thread="fresh")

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
    assert tester.out.read_bytes().decode().splitlines() == ["RESULT: FAIL", "FAILED test_a"]
    result = tester.out.relative_to(tester.root).as_posix()
    assert cli.main(["assessment", "request", "FEA-1", "--task", "T1", "--kind", "acceptance",
                     "--attempt", "1", "--result", result, "--exit-code", "1", "--failed", "test_a",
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
    monkeypatch.setattr(cli, "_reviewed_task", lambda *args: (head, "frozen"))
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
