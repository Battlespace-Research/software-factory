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

ASSIGNMENT = "T1:r1:lens-correctness:primary"


@pytest.fixture
def owned(records, monkeypatch):
    from swfactory.sessions import Session

    session = Session(records, "FEA-1")
    lead = session.acquire("codex", "same")["run"]
    identify(monkeypatch, lead)
    output = records / "T1-r1-correctness.md"
    row = dict(role="lens-correctness", output=str(output), policy={"require": ["a"]}, revision="abc",
               targets={"project": "aaa"}, round=1, reviewer="primary", attempt=1)
    return session, lead, row


def test_worker_cannot_publish_another_assignment(owned, records, monkeypatch):
    from swfactory.sessions import Refused

    session, lead, row = owned
    resolve = lambda key: row
    grant = session.register("helper", ASSIGNMENT, resolve)
    identify(monkeypatch, grant["run"], "helper")
    assert session.check()["assignment"] == ASSIGNMENT
    before = session.path.read_bytes()
    wrong = records / "T1-r1-design.md"
    for assignment, output in [(ASSIGNMENT, str(wrong)), ("T2:r1:lens-correctness:primary", row["output"])]:
        with pytest.raises(Refused):
            with session.job(assignment, resolve, worker_ok=True, output=output):
                wrong.write_text("unauthorized")
    with pytest.raises(Refused), session.mutation():
        wrong.touch()
    assert not wrong.exists() and session.path.read_bytes() == before
    with session.job(ASSIGNMENT, resolve, worker_ok=True, output=row["output"]) as job:
        assert ASSIGNMENT in session.status()["jobs"]
        with job.publish():
            (records / "T1-r1-correctness.md").write_text("ok")
    assert not session.status()["jobs"]
    identify(monkeypatch, lead)
    session.unregister("helper")
    identify(monkeypatch, grant["run"], "helper")
    with pytest.raises(Refused):
        session.check()


def test_transitions(owned, monkeypatch):
    from swfactory.sessions import Refused

    session, lead, row = owned
    resolve = lambda key: row
    grant = session.register("helper", ASSIGNMENT, resolve)
    for name in ("helper", "second"):
        with pytest.raises(Refused):
            session.register(name, ASSIGNMENT, resolve)
    with pytest.raises(Refused):
        session.release("worker still registered")
    identify(monkeypatch, grant["run"], "helper")
    with pytest.raises(Refused):
        session.begin(ASSIGNMENT, resolve)
    with session.job(ASSIGNMENT, resolve, worker_ok=True, output=row["output"]):
        identify(monkeypatch, lead)
        with pytest.raises(Refused):
            session.unregister("helper")
    session.unregister("helper")
    session.begin(ASSIGNMENT, resolve)
    with pytest.raises(Refused):
        session.release("native job still running")
    with pytest.raises(Refused):
        session.begin(ASSIGNMENT, resolve)
    with pytest.raises(Refused):
        session.end("another")
    session.end(ASSIGNMENT)
    with pytest.raises(Refused):
        session.end(ASSIGNMENT)
    session.release("done")


@pytest.mark.parametrize("field", ["policy", "revision", "targets", "round", "reviewer", "attempt", "role", "output"])
def test_stale_completion_cannot_overwrite(owned, field, records):
    from swfactory.sessions import Refused

    session, _, row = owned
    destination = records / "T1-r1-correctness.md"
    destination.write_text("current")
    with session.job(ASSIGNMENT, lambda key: row, output=row["output"]) as job:
        row[field] = "changed"
        with pytest.raises(Refused), job.publish():
            destination.write_text("stale")
    assert destination.read_text() == "current"
    assert session.status()["jobs"] == {}


def test_recovery_during_job_keeps_successor(owned, monkeypatch):
    from swfactory.sessions import Refused

    session, lead, row = owned
    resolve = lambda key: row
    worker = session.register("helper", ASSIGNMENT, resolve)["run"]
    identify(monkeypatch, worker, "helper")
    with session.job(ASSIGNMENT, resolve, worker_ok=True, output=row["output"]) as job:
        session.recover(lead, True, True, "owner stopped work")
        identify(monkeypatch, session.acquire("codex", "same")["run"])
        session.begin(ASSIGNMENT, resolve)
        before = session.path.read_bytes()
        with pytest.raises(Refused), job.publish():
            pytest.fail("stale job published")
    assert session.path.read_bytes() == before
    identify(monkeypatch, worker, "helper")
    with pytest.raises(Refused):
        session.check()


def test_exception_cleans_up_but_leaves_access_control(owned, monkeypatch):
    from swfactory.sessions import Refused

    session, _, row = owned
    with pytest.raises(KeyboardInterrupt), session.job(ASSIGNMENT, lambda key: row):
        raise KeyboardInterrupt
    assert not session.status()["jobs"]
    with session.mutation():
        pass
    monkeypatch.delenv("SW_FACTORY_RUN")
    with pytest.raises(Refused), session.mutation():
        pytest.fail("anonymous change")


@pytest.mark.parametrize("stale", [False, True])
def test_all_mutations_refuse_without_current_lead(records, project, owned, stale, monkeypatch, capsys):
    from swfactory.cli import main

    session, _, _ = owned
    if stale:
        identify(monkeypatch, "expired")
    else:
        monkeypatch.delenv("SW_FACTORY_SESSION")
    commands = [
        "work set-status FEA-1 --stage review --state done --next wait --note test",
        "approve FEA-1 plan --rev 1 --approver Name --commit abc --quote test",
        "target start FEA-1 .", "target finish FEA-1 .", "target check FEA-1 . --fix",
        "gate FEA-1 --spot-check test",
        "role freeze --item FEA-1 --artifact T1 --round 1 --host openai",
        "role run lens-correctness --item FEA-1 --artifact T1 --round 1 --host openai --prompt input --out invalid",
    ]
    project_args = ["--project", str(records)]
    argv = [command.split() + project_args for command in commands]
    argv.append(["panel", "combine", str(project), "--task", "T1", "--round", "1"])

    def snapshot():
        return ({p: p.read_bytes() for p in project.rglob("*") if p.is_file()},
                run_git(records, "for-each-ref"), session.path.read_bytes())

    before = snapshot()
    for args in argv:
        assert main(args) == 1, args
        assert "SW_FACTORY" in capsys.readouterr().err
        assert snapshot() == before


def test_prompt_observer_stays_external(project, records, tmp_path):
    from swfactory.cli import main

    template = tmp_path / "example.md"
    template.write_text("External prompt")
    for output, expected in [(project / "malicious.md", 1), (tmp_path / "safe.md", 0)]:
        assert main(["prompt", "render", str(template), "--out", str(output)]) == expected
        assert output.exists() == (expected == 0)


@pytest.mark.parametrize("mode", ["off", "report"])
def test_cli_worker_redirect_and_stale_publication(records, project, owned, monkeypatch, tmp_path, capsys, mode):
    from hashlib import sha256
    from types import SimpleNamespace

    from swfactory import cli
    from swfactory.assignments import freeze
    from swfactory.config import load_project_config

    monkeypatch.delenv("FACTORY_HOME", raising=False)
    session, lead, _ = owned
    spec = project / "spec.md"
    spec.write_text("Status: rev 1\ncontent")
    settings = records / "sw-factory.yaml"
    settings.write_text(settings.read_text() + f"  verification: {mode}\n")
    cfg = load_project_config(settings)
    fixture = tmp_path / project.name
    freeze(fixture, cfg, "spec", 1, "openai", "openai", sha256(b"content").hexdigest(),
           ["doc-reviewer-b"], revision=1)
    directory = project / "assignments/spec"
    directory.mkdir(parents=True)
    (directory / "r1.json").write_bytes((fixture / "assignments/spec/r1.json").read_bytes())
    project_args = ["--project", str(records)]
    key = "spec:r1:doc-reviewer-b:primary"
    assert cli.main(["session", "register", "FEA-1", "--worker", "helper",
                     "--assignment", key, *project_args]) == 0
    identify(monkeypatch, json.loads(capsys.readouterr().out)["run"], "helper")
    before = session.path.read_bytes()
    assert cli.main(["role", "freeze", "--item", "FEA-1", "--artifact", "T1", "--round", "1",
                     "--host", "openai", *project_args]) == 1
    assert cli.main(["panel", "combine", str(project), "--task", "T1", "--round", "1"]) == 1
    assert session.path.read_bytes() == before and not (project / "assignments/T1").exists()
    prompt = tmp_path / "prompt.md"
    prompt.write_text("review")
    output = project / "reviews/spec-r1-doc-reviewer-b.md"
    output.parent.mkdir()
    output.write_text("old")
    invocations = []

    def run(inv, role, text, staged, **kwargs):
        assert staged != output
        assert key in session.status()["jobs"]
        invocations.append(staged)
        staged.write_text("current")
        if len(invocations) == 2:
            spec.write_text("Status: rev 1\nedited during call")
        return SimpleNamespace(ok=True, out_path=staged)

    monkeypatch.setattr(cli, "run_invocation", run)

    def invoke(out):
        return cli.main(["role", "run", "doc-reviewer-b", "--item", "FEA-1", "--artifact", "spec",
                         "--round", "1", "--host", "openai", "--prompt", str(prompt), "--out", str(out),
                         *project_args])

    assert invoke(project / "wrong.md") == 1
    assert not invocations and not (project / "wrong.md").exists()
    assert invoke(output) == 0
    assert output.read_text() == "current"
    if mode == "report":
        record = project / "assignments/spec/r1/doc-reviewer-b--primary/attempt-1.json"
        saved = json.loads(record.read_bytes())
        assert saved["grant"] and saved["run"] == os.getenv("SW_FACTORY_RUN") and saved["allowed"]
    output.write_text("newer")
    assert invoke(output) == 1
    assert not output.exists() and not session.status()["jobs"]
    archive = project / "assignments/spec/reports/archive"
    assert any(p.read_text() == "newer" for p in archive.rglob(output.name))
    identify(monkeypatch, lead)
    assert cli.main(["session", "unregister", "FEA-1", "--worker", "helper", *project_args]) == 0


def test_lead_can_drain_obsolete_native_job(owned):
    session, _, row = owned
    session.begin(ASSIGNMENT, lambda key: row)
    row["revision"] = "changed"
    session.end(ASSIGNMENT)
    session.release("obsolete job ended")


@pytest.mark.parametrize("fault", ["lead", "duplicate", "kind", "run", "output", "digest", "owner"])
def test_invalid_worker_state_is_read_only(owned, fault, monkeypatch, records, project):
    from swfactory.cli import main

    session, _, row = owned
    resolve = lambda key: row
    identify(monkeypatch, session.register("helper", ASSIGNMENT, resolve)["run"], "helper")
    with session.job(ASSIGNMENT, resolve, worker_ok=True, output=row["output"]):
        original = session.path.read_bytes()
        state = json.loads(original)
        worker = state["workers"]["helper"]
        if fault == "lead":
            worker["lead"] = "stale"
        elif fault == "duplicate":
            state["workers"]["other"] = dict(worker, session="other")
        elif fault == "owner":
            state["owner"] = None
        else:
            state["jobs"][ASSIGNMENT][fault] = "invalid"
        bad = json.dumps(state).encode()
        session.path.write_bytes(bad)
        try:
            for action in ("status", "check"):
                assert main(["session", action, "FEA-1", "--project", str(records)]) == 2
                assert session.path.read_bytes() == bad
        finally:
            session.path.write_bytes(original)


def _commit_empty(repo):
    run_git(repo, "-c", "user.name=Tester", "-c", "user.email=test@example.org",
            "commit", "--allow-empty", "-qm", "new revision")
    return run_git(repo, "rev-parse", "HEAD")


@pytest.mark.parametrize("beside, mapped", [(True, True), (False, True), (True, False), (False, False)])
def test_current_code_assignment(records, project, owned, monkeypatch, tmp_path, beside, mapped):
    from swfactory import cli
    from swfactory.assignments import freeze
    from swfactory.config import load_project_config
    from swfactory.locate import find_project
    from swfactory.session_cli import assignment
    from swfactory.sessions import Refused
    from swfactory.workitems import find_work_item

    monkeypatch.delenv("FACTORY_HOME", raising=False)
    root = records
    config = records / "sw-factory.yaml"
    if beside:
        root = tmp_path / "product"
        run_git(tmp_path, "init", "-q", "product")
        config.write_text(config.read_text() + "layout: beside\nproduct_root: ../product\n")
    sha = _commit_empty(root)
    if mapped:
        branch = run_git(root, "branch", "--show-current")
        (project / "targets.yaml").write_text(f"- {{path: ., branch: {branch}, base: base, start: {sha}}}\n")
    cfg = load_project_config(config)
    # A Codex host can dispatch its native reviewer for Claude-authored work.
    freeze(project, cfg, "T1", 1, "openai", "claude", ".@" + sha if mapped else sha, ["lens-correctness"])
    args = ["FEA-1", "--project", str(records), "--assignment", ASSIGNMENT]
    assert cli.main(["session", "begin", *args]) == 0
    _commit_empty(root)
    paths = find_project(records)
    with pytest.raises(Refused, match="changed"):
        assignment(paths, find_work_item(records, "FEA-1"), ASSIGNMENT)
    assert cli.main(["session", "end", *args]) == 0
    assert not owned[0].status()["jobs"]


def test_observer_legacy_config(records, project, tmp_path):
    from swfactory.cli import main

    (records / "sw-factory.yaml").write_text("project: Test\nbuilds: bogus\n")
    template = tmp_path / "example.md"
    template.write_text("Example")
    assert main(["prompt", "render", str(template), "--out", str(project / "prompt.md")]) == 0


@pytest.mark.parametrize("change", ["round", "attempt", "policy", "target"])
def test_real_assignment_cannot_publish_changed_inputs(owned, project, records, monkeypatch, change):
    from swfactory.assignments import digest, freeze
    from swfactory.config import load_project_config
    from swfactory.locate import find_project
    from swfactory.session_cli import assignment
    from swfactory.sessions import Refused
    from swfactory.workitems import find_work_item

    monkeypatch.delenv("FACTORY_HOME", raising=False)
    sha = _commit_empty(records)
    cfg = load_project_config(records / "sw-factory.yaml")
    paths = find_project(records)
    item = find_work_item(records, "FEA-1")
    row = freeze(project, cfg, "T1", 1, "openai", "openai", sha, ["lens-correctness"])
    directory = project / "assignments/T1"
    session, _, _ = owned
    with session.job(ASSIGNMENT, lambda key: assignment(paths, item, key)) as job:
        if change == "round":
            freeze(project, cfg, "T1", 2, "openai", "openai", sha, ["lens-correctness"])
        elif change == "attempt":
            folder = directory / "r1/lens-correctness--primary"
            folder.mkdir(parents=True, exist_ok=True)
            (folder / "attempt-1.json").write_text("{}")
        elif change == "policy":
            del row["digest"]
            row["policy"]["verification"] = "required"
            row["digest"] = digest(row)
            (directory / "r1.json").write_text(json.dumps(row))
        else:
            _commit_empty(records)
        with pytest.raises(Refused), job.publish():
            pytest.fail("stale assignment published")


def test_gate_job_checks_current_reviews(project, records, owned):
    from argparse import Namespace

    from swfactory.locate import find_project
    from swfactory.session_cli import gate
    from swfactory.sessions import Refused
    from swfactory.workitems import find_work_item

    session, _, _ = owned

    def run(args):
        with args.gate_job.publish():
            assert True
        (project / "reviews").mkdir()
        (project / "reviews/report.md").write_text("changed")
        with pytest.raises(Refused), args.gate_job.publish():
            pytest.fail("stale gate published")
        return 0

    assert gate(Namespace(), find_project(records), find_work_item(records, "FEA-1"), session, run) == 0
    assert not session.status()["jobs"]


def test_native_report_requires_current_job(owned):
    from swfactory.sessions import Refused

    session, _, row = owned
    with pytest.raises(Refused, match="session begin"), session.mutation(native=ASSIGNMENT):
        pytest.fail("no active job")
    session.begin(ASSIGNMENT, lambda key: row)
    with session.mutation(native=ASSIGNMENT) as lead:
        assert lead["session"] == "same"
    session.end(ASSIGNMENT)
    with pytest.raises(Refused, match="session begin"), session.mutation(native=ASSIGNMENT):
        pytest.fail("finished job")


def test_owner_report_records_unknown_and_allows_release(records, project, monkeypatch, capsys):
    from swfactory.cli import main

    cfg = records / "sw-factory.yaml"
    cfg.write_text(cfg.read_text() + "  verification: report\n")
    args = ["FEA-1", "--project", str(records)]
    assert main(["session", "acquire", *args, "--host", "codex", "--session", "same"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["owner"]["evidence"]["status"] == "unknown"
    identify(monkeypatch, result["run"])
    cfg.write_text(cfg.read_text().replace("verification: report", "verification: required"))
    assert main(["session", "check", *args]) == 1
    assert main(["session", "release", *args, "--note", "strict unavailable"]) == 0

