"""Session claims are shared by Git worktrees. All fixtures live in disposable repositories."""
import json
import os
import subprocess
import sys
import time

import pytest

from swfactory.gitutil import run_git


@pytest.fixture
def records(tmp_path, monkeypatch):
    monkeypatch.delenv("SW_FACTORY_SESSION", raising=False)
    monkeypatch.delenv("SW_FACTORY_RUN", raising=False)
    run_git(tmp_path, "init", "-q", "records")
    return tmp_path / "records"


def identify(env, run, name="same"):
    env.setenv("SW_FACTORY_SESSION", name)
    env.setenv("SW_FACTORY_RUN", run)


def test_simultaneous_leads_across_worktrees(records, monkeypatch):
    from swfactory.sessions import Refused, Session

    linked = records.parent / "linked"
    run_git(records, "worktree", "add", "--orphan", "-q", "-b", "linked", str(linked))
    script = """
from swfactory.sessions import Session, Refused
from pathlib import Path
import sys, time
item = Session(Path(sys.argv[1]), "FEA-1")
Path(sys.argv[2]).touch()
deadline = time.monotonic() + 15
while not Path(sys.argv[3]).exists():
    assert time.monotonic() < deadline
    time.sleep(.01)
try:
    print(item.acquire("codex", "same")["run"])
except Refused:
    sys.exit(1)
"""
    start = records.parent / "go"
    ready = [records.parent / f"ready{i}" for i in range(2)]
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    racers = [subprocess.Popen([sys.executable, "-B", "-c", script, str(path), str(flag), str(start)],
                               stdout=subprocess.PIPE, text=True, env=env)
              for path, flag in zip((records, linked), ready)]
    try:
        deadline = time.monotonic() + 15
        while not all(flag.exists() for flag in ready):
            assert time.monotonic() < deadline and all(p.poll() is None for p in racers)
            time.sleep(.01)
        start.touch()
        winner = "".join(p.communicate(timeout=15)[0] for p in racers).strip()
        assert sorted(p.returncode for p in racers) == [0, 1]
    finally:
        for p in racers:
            if p.poll() is None:
                p.kill()
                p.wait()
    first, other = Session(records, "FEA-1"), Session(linked, "FEA-1")
    assert other.status()["owner"]["run"] == winner
    identify(monkeypatch, winner)
    other.release("awaiting review")
    successor = first.acquire("claude", "same")
    assert successor["run"] != winner and successor["transfer"]["note"] == "awaiting review"
    before = first.path.read_bytes()
    with pytest.raises(Refused):
        other.release("old identity")
    with pytest.raises(Refused):
        other.recover(winner, True, True, "late recovery")
    assert first.path.read_bytes() == before


def test_explicit_recovery_after_crash(records, monkeypatch):
    from swfactory.sessions import Refused, Session

    item = Session(records, "FEA-1")
    assert item.status()["owner"] is None and not item.path.parent.exists()
    run = item.acquire("claude", "same")["run"]
    with pytest.raises(Refused):
        item.check()
    with pytest.raises(Refused):
        item.acquire("codex", "next")
    identify(monkeypatch, run, "other")
    with pytest.raises(Refused):
        item.release("wrong identity")
    identify(monkeypatch, run)
    assert item.check()["identity"] == "lead"
    for args in [(run, False, True, "x"), (run, True, False, "x")]:
        with pytest.raises(ValueError):
            item.recover(*args)
    with pytest.raises(Refused):
        item.recover("old", True, True, "x")
    with pytest.raises(ValueError):
        item.release(" ")
    item.recover(run, True, True, "confirmed stopped")
    with pytest.raises(Refused):
        item.check()
    assert item.status()["transfer"]["action"] == "recover"
    assert item.status()["owner"] is None


def test_lock_is_per_item_and_bounded(records, monkeypatch):
    from swfactory import sessions

    first = sessions.Session(records, "FIX-1")
    with sessions._lock(first.path):
        second = sessions.Session(records, "FIX-2")
        assert second.acquire("codex", "same")["owner"]
        monkeypatch.setattr(sessions, "LOCK_TIMEOUT", .05)
        with pytest.raises(sessions.Refused, match="lock"):
            first.acquire("codex", "same")
    assert first.status()["owner"] is None


def test_invalid_state_and_interrupted_write_fail_closed(records, monkeypatch):
    from swfactory.sessions import Session

    item = Session(records, "FEA-1")
    identify(monkeypatch, item.acquire("codex", "same")["run"])
    before = item.path.read_bytes()
    with monkeypatch.context() as patch:
        def crash(*args):
            raise OSError("simulated interruption")

        patch.setattr(os, "replace", crash)
        with pytest.raises(OSError):
            item.release("interrupted")
    assert item.path.read_bytes() == before
    state = json.loads(before)
    for bad in ["{", "[]", "{}", *(json.dumps(state | update) for update in
                [{"version": 2}, {"owner": {}}, {"workers": []}, {"jobs": {"oops": {}}}, {"item": "FIX-8"}])]:
        item.path.write_text(bad)
        with pytest.raises(ValueError):
            item.acquire("codex", "same")
        assert item.path.read_text() == bad


@pytest.fixture
def project(records):
    (records / "sw-factory.yaml").write_text("project: Test\norchestration:\n  ownership: true\n")
    work = records / "sw-factory/work/FEA-1-session"
    work.mkdir(parents=True)
    (work / "progress.md").write_text("pending test\n")
    return work


def test_session_cli(project, records, capsys, monkeypatch):
    from swfactory.cli import main

    def run(action, *args, code=0):
        assert main(["session", action, "FEA-1", "--project", str(records), *args]) == code
        output = capsys.readouterr()
        if code:
            assert output.err and not output.out
            return
        result = json.loads(output.out)
        assert result["action"] == action and result["item"] == "FEA-1"
        return result

    assert run("status")["owner"] is None
    lead = run("acquire", "--host", "codex", "--session", "same")
    run("check", code=1)
    identify(monkeypatch, lead["run"])
    assert run("check")["identity"] == "lead"
    before = (project / "progress.md").read_bytes()
    handoff = run("release", "--note", "resume tests")["transfer"]
    assert handoff["snapshot"]["pending"] == "pending test"
    assert run("status")["transfer"] == handoff
    assert (project / "progress.md").read_bytes() == before


def test_recovery_race_and_explicit_beside_home(project, records, tmp_path, monkeypatch):
    """A recovery begun on a linked checkout cannot clear the successor who won the race."""
    from swfactory import cli

    product = tmp_path / "product"
    linked = tmp_path / "linked-product"
    run_git(tmp_path, "init", "-q", str(product))
    run_git(product, "worktree", "add", "--orphan", "-q", "-b", "linked", str(linked))
    (records / "sw-factory.yaml").write_text(
        "project: Test\nlayout: beside\nproduct_root: ../product\norchestration:\n  ownership: true\n")
    from swfactory.sessions import Session

    monkeypatch.chdir(product)
    item = Session(records, "FEA-1")
    old = item.acquire("claude", "same")["run"]
    identify(monkeypatch, old)
    script = """
from swfactory import cli, sessions
from pathlib import Path
import sys, time
original = sessions._lock
def pause(path):
    Path(sys.argv[3]).touch()
    deadline = time.monotonic() + 15
    while not Path(sys.argv[4]).exists():
        assert time.monotonic() < deadline
        time.sleep(.01)
    return original(path)
sessions._lock = pause
raise SystemExit(cli.main(["session", "recover", "FEA-1", "--project", sys.argv[1],
                           "--expected-run", sys.argv[2], "--owner-confirmed", "--drained", "--note", "stale"]))
"""
    waiting, resume = tmp_path / "waiting", tmp_path / "resume"
    env = dict(os.environ, PYTHONPATH=os.pathsep.join(sys.path))
    child = subprocess.Popen([sys.executable, "-B", "-c", script, str(records), old, str(waiting), str(resume)],
                             cwd=linked, stdout=subprocess.PIPE, stderr=subprocess.PIPE, env=env, text=True)
    try:
        deadline = time.monotonic() + 15
        while not waiting.exists():
            assert time.monotonic() < deadline and child.poll() is None
            time.sleep(.01)
        item.release("handoff")
        assert cli.main(["session", "acquire", "FEA-1", "--project", str(records),
                         "--host", "codex", "--session", "same"]) == 0
        before = item.path.read_bytes()
        resume.touch()
        _, error = child.communicate(timeout=15)
        assert child.returncode == 1 and "expected run" in error
        assert item.path.read_bytes() == before and item.status()["owner"]["run"] != old
    finally:
        if child.poll() is None:
            child.kill()
            child.wait()

def test_handoff_rechecks_snapshot_before_grant(project, records, capsys, monkeypatch):
    from swfactory.cli import main
    from swfactory.sessions import Session

    def call(action, *args):
        return main(["session", action, "FEA-1", "--project", str(records), *args])

    approvals = project / "approvals"
    approvals.mkdir()
    approval = approvals / "spec-rev1.md"
    approval.write_text("accepted")
    assert call("acquire", "--host", "codex", "--session", "same") == 0
    identify(monkeypatch, json.loads(capsys.readouterr().out)["run"])
    assert call("release", "--note", "resume next unit") == 0
    state = Session(records, "FEA-1")
    before = state.path.read_bytes()
    approval.write_text("changed")
    assert call("acquire", "--host", "claude", "--session", "next") == 1
    assert state.path.read_bytes() == before
    assert "approvals" in capsys.readouterr().err
    approval.write_text("accepted")
    assert call("acquire", "--host", "claude", "--session", "next") == 0
    assert state.status()["owner"]["host"] == "claude"


def _call_cli(root, action, *args):
    from swfactory.cli import main
    return main(["session", action, "FEA-1", "--project", str(root), *args])


def _commit(root):
    run_git(root, "add", ".")
    run_git(root, "-c", "user.name=Example", "-c", "user.email=fixture@example.org", "commit", "-qm", "fixture")


@pytest.mark.parametrize("linked", [True, False])
def test_handoff_across_unrelated_changes(project, records, monkeypatch, capsys, linked):
    _commit(records)
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "same") == 0
    identify(monkeypatch, json.loads(capsys.readouterr().out)["run"])
    assert _call_cli(records, "release", "--note", "next") == 0
    if linked:
        new = records.parent / "next"
        run_git(records, "worktree", "add", "-q", "-b", "successor", str(new))
    else:
        new = records
        other = project.parent / "FIX-2-other"
        other.mkdir()
        (other / "progress.md").write_text("unrelated")
        _commit(records)
    assert _call_cli(new, "acquire", "--host", "claude", "--session", "new") == 0


def test_explicit_handoff_reconciliation(project, records, monkeypatch, capsys):
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "same") == 0
    run = json.loads(capsys.readouterr().out)["run"]
    identify(monkeypatch, run)
    assert _call_cli(records, "release", "--note", "next") == 0
    capsys.readouterr()
    (project / "progress.md").write_text("Updated")
    acquire = records, "acquire", "--host", "claude", "--session", "new"
    assert _call_cli(*acquire) == 1
    assert _call_cli(*acquire, "--accept-handoff", "other", "--note", "checked") == 1
    assert _call_cli(*acquire, "--accept-handoff", run) == 2
    assert _call_cli(*acquire, "--accept-handoff", run, "--note", "checked") == 0
    handoff = json.loads(capsys.readouterr().out)["transfer"]
    assert handoff["accepted"]["note"] == "checked" and "pending" in handoff["accepted"]["changed"]
    assert handoff["snapshot"]["pending"] == "pending test"


def test_recover_missing_target(project, records, capsys):
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "same") == 0
    run = json.loads(capsys.readouterr().out)["run"]
    (project / "targets.yaml").write_text("- {path: missing, branch: topic, base: main, start: abc}\n")
    recover = records, "recover", "--expected-run", run, "--note", "stopped"
    assert _call_cli(*recover) == 2
    assert capsys.readouterr().err
    assert _call_cli(*recover, "--drained", "--owner-confirmed") == 0
    assert json.loads(capsys.readouterr().out)["transfer"]["snapshot"]["error"]


def test_cli_invalid_state_and_opt_out(project, records, capsys):
    from swfactory.sessions import Session

    state = Session(records, "FEA-1")
    state.path.parent.mkdir(parents=True)
    state.path.write_text("bad")
    assert _call_cli(records, "status") == 2
    result = capsys.readouterr()
    assert result.err and not result.out
    (records / "sw-factory.yaml").write_text("project: Test\n")
    assert _call_cli(records, "status") == 2
    result = capsys.readouterr()
    assert "ownership" in result.err and not result.out

def test_legacy_project_keeps_handler_diagnostics(project, records, monkeypatch):
    from swfactory import cli
    from argparse import Namespace

    (records / "sw-factory.yaml").write_text("project: Test\nbuilds: bogus\n")
    def legacy(args):
        return 42
    monkeypatch.setattr(cli, "_cmd_work_set_status", legacy)
    assert cli._dispatch(Namespace(project=records), legacy) == 42

