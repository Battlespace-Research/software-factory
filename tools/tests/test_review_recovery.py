"""Review recovery uses the real CLI, records and votes with a simulated provider."""
import json
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from swfactory import cli, evidence, roster, session_cli
from swfactory.gitutil import run_git
from test_cli_roster import evidence_project, review
from test_roster import BLOCK, PASS

ROLE = "doc-reviewer-b"
PEER = "second"
KEY = f"spec:r1:{ROLE}:{PEER}"


def read(path):
    return json.loads(path.read_bytes())


class Review:
    def __init__(self, work, monkeypatch, prompt):
        self.work = work
        self.root = work.parents[2]
        self.project = ["--project", str(self.root)]
        self.spec = work / "spec.md"
        self.spec.write_text("Status: rev 1\nOriginal\n")
        evidence_project(work, monkeypatch)
        self.output = work / f"reviews/spec-r1-{ROLE}--{PEER}.md"
        self.pending = work / f"assignments/spec/reports/r1-{ROLE}--{PEER}.native.json"
        self.receipt = self.pending.with_suffix("").with_suffix(".json")
        self.folder = work / f"assignments/spec/r1/{ROLE}--{PEER}"
        prompt.write_text("Review this document")
        self.command = ["role", "run", ROLE, "--host", "openai", "--author", "openai", "--item", "FEA-9",
                        "--artifact", "spec", "--round", "1", "--revision", "1", "--reviewer", PEER,
                        "--prompt", str(prompt), "--out", str(self.output), *self.project]
        self.answer = PASS
        self.on_run = None

        def provider(inv, resolved, text, stage, **kw):
            if self.on_run:
                self.on_run()
            stage.write_bytes(self.answer)
            return SimpleNamespace(ok=True, observation=None, out_path=stage)

        monkeypatch.setattr(cli, "run_invocation", provider)

    def host(self, phase="start", *extra, session="independent", key=KEY):
        return cli.main(["role", "evidence", "FEA-9", "--assignment", key, "--phase", phase,
                         "--session", session, *self.project, *extra])

    def combine(self):
        return cli.main(["panel", "combine", str(self.work), "--document", "spec", "--revision", "1",
                         "--round", "1"])

    def stop(self):
        def interrupt():
            raise KeyboardInterrupt

        self.on_run = interrupt
        with pytest.raises(KeyboardInterrupt):
            cli.main(self.command)
        self.on_run = None
        return read(self.receipt)["attempt"]


@pytest.fixture
def case(review, monkeypatch, tmp_path):
    work, _, _ = review
    case = Review(work, monkeypatch, tmp_path / "external.md")
    # Use the command double installed by Review for both assigned peers.
    primary = case.command.copy()
    primary[primary.index(PEER)] = "primary"
    primary[primary.index(str(case.output))] = str(work / f"reviews/spec-r1-{ROLE}.md")
    assert cli.main(primary) == 0
    return case


def test_replace_stopped_command(case, capsys):
    token = case.stop()
    assert case.host() == 1
    assert f"--replace-stopped-command {token}" in capsys.readouterr().err
    assert replace(case, token) == 0
    assert case.combine() == 2
    case.output.write_bytes(PASS)
    assert case.host("finish") == 0
    assert case.combine() == 0


def test_ordinary_dispatch_under_lock(case, monkeypatch):
    real = session_cli.record_lock
    calls = []
    active = []

    @contextmanager
    def observe(work, path):
        with real(work, path):
            if path == case.pending:
                calls.append("locked")
                active.append(path)
            try:
                yield
            finally:
                if path == case.pending:
                    active.pop()

    monkeypatch.setattr(session_cli, "record_lock", observe)
    case.on_run = lambda: calls.append("held" if active else "executing")
    assert cli.main(case.command) == 0
    assert calls == ["locked", "executing", "locked"]
    receipt = read(case.receipt)
    assert read(case.folder / "attempt-1.json")["token"] == receipt["attempt"]
    assert case.combine() == 0
    assert case.host() == 0
    token = read(case.pending)["token"]
    assert token != receipt["attempt"] and token == read(case.receipt)["attempt"]
    case.output.write_bytes(PASS)
    assert case.host("finish") == 0
    assert calls[-2:] == ["locked", "locked"] and len(calls) == 5
    assert case.host("finish") != 0
    assert read(case.folder / "attempt-2.json")["token"] == token
    assert case.combine() == 0


def replace(case, token, session="independent", key=KEY):
    return case.host("start", "--replace-stopped-command", token, session=session, key=key)


def attempts(case):
    return [read(path) for path in sorted(case.folder.glob("attempt-*.json"))]


@pytest.mark.parametrize("interruption", ["closed", "reserved", "pending", "receipt", "none"])
def test_resume_interrupted(case, monkeypatch, interruption):
    case.answer = BLOCK
    assert cli.main(case.command) == 0
    token = case.stop()
    assert read(case.receipt)["pending"][0]["id"] == "R1"
    with monkeypatch.context() as mp:
        def after(fn, stage, target=None):
            def wrapped(*args, **kwargs):
                result = fn(*args, **kwargs)
                if stage == interruption and (target is None or args[0] == target):
                    raise KeyboardInterrupt
                return result
            return wrapped

        mp.setattr(evidence, "finish", after(evidence.finish, "closed"))
        mp.setattr(evidence, "start", after(evidence.start, "reserved"))
        mp.setattr(roster, "_replace", after(after(roster._replace, "pending", case.pending),
                                             "receipt", case.receipt))
        if interruption != "none":
            with pytest.raises(KeyboardInterrupt):
                replace(case, token)
    assert case.combine() == 2
    if interruption != "none":
        assert replace(case, token, "competing") != 0
    if interruption == "receipt":
        # Replacement is already complete. Losing marker cleanup cannot authorize replay.
        assert replace(case, token) != 0
    else:
        assert replace(case, token) == 0
    first, old, new = attempts(case)
    assert old["status"] == "failed" and not old["allowed"] and old["token"] == token
    assert new["status"] == "open" and new["session"] == "independent"
    assert token != new["token"] == read(case.receipt)["attempt"] == read(case.pending)["token"]
    assert read(case.receipt)["pending"][0]["id"] == "R1"
    assert len(list((case.work / "assignments/spec/native-sessions/r1").glob("*.json"))) == 1
    assert replace(case, token) != 0
    assert case.combine() == 2
    case.output.write_bytes(PASS)
    assert case.host("finish", session="other") != 0
    assert case.host("finish") == 0
    assert case.combine() == 1  # a bare PASS cannot clear the earlier objection
    assert replace(case, token) != 0
    assert len(attempts(case)) == 3


@pytest.mark.parametrize("field", ["item", "assignment", "identity", "role", "reviewer", "revision", "round",
                                   "session", "run", "grant", "output", "provider", "token", "status",
                                   "verification", "fallback", "model", "effort", "lead_start", "requested"])
def test_reject_changed_attempt(case, field):
    from swfactory.assignments import digest

    token = case.stop()
    path = case.folder / "attempt-1.json"
    record = read(path)
    if field == "lead_start":
        record[field]["session_sha256"] = "other"
    elif field == "requested":
        record[field]["model"] = "other"
    elif field == "fallback":
        record[field] = True
    else:
        record[field] = "failed" if field == "status" else "different"
    del record["digest"]
    record["digest"] = digest(record)
    path.write_text(json.dumps(record))
    assert replace(case, token) != 0
    assert attempts(case) == [record] and not case.pending.exists()
    assert read(case.receipt)["attempt"] == token


@pytest.mark.parametrize("change", ["mode", "owned", "host", "lead", "same", "stale", "receipt",
                                    "policy", "document", "round", "other role", "reviewer"])
def test_reject_changed_request(case, monkeypatch, capsys, change):
    token = case.stop()
    settings = case.root / "sw-factory.yaml"
    options = {}
    if change in ("mode", "owned"):
        setting = "verification: off" if change == "mode" else "verification: report\n  ownership: true"
        settings.write_text(settings.read_text().replace("verification: report", setting))
        if change == "owned":
            run_git(case.root, "init", "-q")
            capsys.readouterr()
            assert cli.main(["session", "acquire", "FEA-9", "--host", "codex", "--session", "supervisor",
                             *case.project]) == 0
            monkeypatch.setenv("SW_FACTORY_RUN", json.loads(capsys.readouterr().out)["run"])
            assert cli.main(["session", "begin", "FEA-9", "--assignment", KEY, *case.project]) == 0
    elif change == "host":
        monkeypatch.setenv("SW_FACTORY_HOST", "claude")
    elif change == "lead":
        monkeypatch.setenv("SW_FACTORY_SESSION", "new")
    elif change == "same":
        options["session"] = "supervisor"
    elif change == "stale":
        token = "not-this-token"
    elif change == "receipt":
        case.receipt.write_text(json.dumps(dict(read(case.receipt), attempt="new")))
    elif change == "policy":
        path = case.work / "assignments/spec/r1.json"
        from swfactory.assignments import digest
        row = read(path)
        row["policy"]["verification"] = "off"
        del row["digest"]
        row["digest"] = digest(row)
        path.write_text(json.dumps(row))
    elif change == "document":
        case.spec.write_text("Status: rev 1\nChanged\n")
    elif change == "round":
        assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "spec", "--round", "2",
                         "--host", "openai", "--author", "openai", "--revision", "1", *case.project]) == 0
    elif change == "other role":
        options["key"] = KEY.replace(ROLE, "doc-reviewer-a")
    else:
        options["key"] = KEY.replace(PEER, "primary")
    assert replace(case, token, **options) != 0
    assert len(attempts(case)) == 1 and attempts(case)[0]["status"] == "open"
    assert not case.pending.exists()


def test_regular_retry_and_native_refusal(case):
    token = case.stop()
    new = case.stop()
    assert new != token and replace(case, token) != 0
    assert cli.main(case.command) == 0 and case.combine() == 0
    assert replace(case, new) != 0
    assert case.host() == 0
    token = read(case.receipt)["attempt"]
    assert replace(case, token, "third") != 0
    assert read(case.pending)["token"] == token
    case.output.write_bytes(PASS)
    assert case.host("finish") == 0 and case.combine() == 0


def test_late_completion(case):
    def handoff():
        token = read(case.receipt)["attempt"]
        assert replace(case, token) == 0
        case.output.write_bytes(PASS)
        assert case.host("finish") == 0

    case.answer = BLOCK
    case.on_run = handoff
    assert cli.main(case.command) != 0
    assert case.output.read_bytes() == PASS and case.combine() == 0
    assert attempts(case)[0]["status"] == "failed"


def test_competing_starts(case):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier

    token = case.stop()
    barrier = Barrier(2)

    def start(session):
        barrier.wait(timeout=10)
        return replace(case, token, session)

    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = list(pool.map(start, ["one", "two"]))
    assert sorted(outcomes) == [0, 1]
    assert len(attempts(case)) == 2
    assert read(case.pending)["session"] == ["one", "two"][outcomes.index(0)]


def test_switch_limits(case, capsys):
    token = case.stop()
    option = ["--replace-stopped-command", token]
    assert case.host("finish", *option) != 0
    assert case.host("start", *option, "--failed") != 0
    assert case.host("start", *option, key="spec:r1:tester:tester-1") != 0
    assert "cannot replace a tester" in capsys.readouterr().err
    assert read(case.receipt)["attempt"] == token and len(attempts(case)) == 1


def test_recovery_guidance(capsys):
    with pytest.raises(SystemExit) as result:
        cli.main(["role", "evidence", "--help"])
    assert result.value.code == 0
    root = Path(__file__).resolve().parents[2]
    for text in [capsys.readouterr().out, *(p.read_text(encoding="utf-8") for p in
                 (root / "docs/guide/reference.md", root / "skills/orchestrate/SKILL.md"))]:
        normalized = " ".join(text.lower().split())
        for required in ("--replace-stopped-command", "report mode", "ownership off", "original lead",
                         "confirm", "stopped", "reviewer", "--phase start", "same token"):
            assert required in normalized
        if "sw-factory role evidence FEA-9" in text:
            assert "receipt already shows the new token" in normalized
            assert "--phase finish" in normalized


def test_changed_code_commit(git_repo, tmp_path, monkeypatch):
    work = git_repo / "sw-factory/work/FEA-9-demo"
    work.mkdir(parents=True)
    (git_repo / "sw-factory.yaml").write_text("project: Demo\norchestration:\n  verification: report\n")
    (git_repo / "REVIEW.md").write_text(
        "---\nlenses: [correctness]\ntracks:\n  feature: [correctness]\n---\n## Lens: correctness\n- Check.\n")
    run_git(git_repo, "switch", "-qc", "sw-factory/FEA-9-demo")
    monkeypatch.setenv("SW_FACTORY_HOST", "codex")
    monkeypatch.setenv("SW_FACTORY_SESSION", "supervisor")
    prompt = tmp_path / "external.txt"
    prompt.write_text("Check")
    output = work / "reviews/T1-r1-correctness.md"

    def interrupt(*args, **kw):
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_invocation", interrupt)
    with pytest.raises(KeyboardInterrupt):
        cli.main(["role", "run", "lens-correctness", "--item", "FEA-9", "--host", "openai", "--author", "claude",
                  "--artifact", "T1", "--round", "1", "--prompt", str(prompt), "--out", str(output),
                  "--project", str(git_repo)])
    token = read(work / "assignments/T1/reports/r1-lens-correctness--primary.json")["attempt"]
    run_git(git_repo, "commit", "--allow-empty", "-qm", "New revision")
    assert cli.main(["role", "evidence", "FEA-9", "--assignment", "T1:r1:lens-correctness:primary",
                     "--phase", "start", "--session", "peer", "--replace-stopped-command", token,
                     "--project", str(git_repo)]) != 0
    assert not output.exists()


@pytest.mark.parametrize("retry", ["command", "host"])
def test_interrupted_receipt_publication(case, monkeypatch, retry):
    token = case.stop()
    publish = roster._replace

    def interrupt(path, data):
        if path == case.receipt:
            raise KeyboardInterrupt
        publish(path, data)

    with monkeypatch.context() as mp:
        mp.setattr(roster, "_replace", interrupt)
        with pytest.raises(KeyboardInterrupt):
            replace(case, token)
    assert read(case.receipt)["attempt"] == token
    archived, = case.receipt.parent.glob("archive/*/" + case.receipt.name)
    assert read(archived) == read(case.receipt)
    assert case.combine() == 2
    if retry == "command":
        newer = case.stop()
        assert newer != token and replace(case, token) != 0
        assert replace(case, newer) == 0
        assert len(attempts(case)) == 4
    else:
        assert replace(case, token) == 0
        assert len(attempts(case)) == 2
    assert read(case.receipt)["attempt"] == read(case.pending)["token"]
    case.output.write_bytes(PASS)
    assert case.host("finish") == 0 and case.combine() == 0


def test_completed_replacement_cannot_block_fresh_start(case, monkeypatch):
    token = case.stop()
    publish = roster._replace

    def after_receipt(path, data):
        publish(path, data)
        if path == case.receipt:
            raise KeyboardInterrupt

    with monkeypatch.context() as mp:
        mp.setattr(roster, "_replace", after_receipt)
        with pytest.raises(KeyboardInterrupt):
            replace(case, token)
    assert replace(case, token) != 0
    assert case.host("finish", "--failed") == 0
    assert case.host("start", session="fresh") == 0
    assert len(attempts(case)) == 3 and read(case.pending)["session"] == "fresh"
    assert case.combine() == 2
