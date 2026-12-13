"""Black-box gate checks. Count real child calls outside the product tree."""
import json
import sys

import pytest

from swfactory import cli
from swfactory.gitutil import run_git


def counter(tag="x", extra=""):
    return f'''"{sys.executable}" -c "from pathlib import Path; p=Path('../calls'); p.open('a').write('{tag}'); {extra}"'''


def gate(records, reviewed, *options, spot="verified", reuse=True):
    args = ["gate", "FEA-1", "--project", str(records), "--reviewed-commit", reviewed, "--spot-check", spot]
    return cli.main(args + (["--reuse-full"] if reuse else []) + list(options))


@pytest.fixture
def case(git_repo):
    repo = git_repo
    (repo / "sw-factory.yaml").write_text(
        "project: demo\napprovers: [owner]\nverify:\n  full: " + json.dumps(counter()) +
        "\nefficiency:\n  environment: {toolchain: '1'}\n", encoding="utf-8")
    (repo / "REVIEW.md").write_text("review criteria")
    run_git(repo, "add", ".")
    run_git(repo, "commit", "-m", "config")
    run_git(repo, "switch", "-c", "sw-factory/FEA-1-demo")
    work = repo / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    return repo, work, run_git(repo, "rev-parse", "HEAD"), repo.parent / "calls"


def test_repeat_after_spot_failure(case):
    repo, work, head, calls = case
    assert gate(repo, head, spot=" ") == 1
    receipt = work / "full-verification.json"
    report = work / "full-verification.md"
    original = (receipt.read_bytes(), report.read_bytes())
    assert calls.read_text() == "x"
    assert gate(repo, head) == 0
    assert gate(repo, head, spot=" ") == 1
    assert calls.read_text() == "x"
    assert (receipt.read_bytes(), report.read_bytes()) == original
    assert "not run again" in (work / "merge-gate.md").read_text(encoding="utf-8")


def test_fresh_replacement_and_options(case):
    repo, work, head, calls = case
    for conflict in (("--milestone", "1"), ("--no-verify",), ("--verified-by", "old", "--verified-at", head)):
        assert gate(repo, head, *conflict) == 2
    assert gate(repo, head, "--no-verify", reuse=False) == 0
    receipt = work / "full-verification.json"
    assert not receipt.exists() and not calls.exists()
    assert gate(repo, head) == 0
    receipt.write_text("{}")
    assert gate(repo, head) == 0
    (work / "full-verification.md").unlink()
    assert gate(repo, head) == 0
    assert calls.read_text() == "xxx"
    assert gate(repo, head, reuse=False) == 0
    assert not receipt.exists() and len(list(work.glob("*.inactive"))) == 3
    assert calls.read_text() == "xxxx"


def change(repo, text):
    (repo / "sw-factory.yaml").write_text(text, encoding="utf-8")
    run_git(repo, "commit", "-am", "change settings")
    return run_git(repo, "rev-parse", "HEAD")


def test_unavailable_inputs_and_build_approval(case):
    repo, work, head, calls = case
    config = (repo / "sw-factory.yaml").read_text(encoding="utf-8")
    receipt = work / "full-verification.json"
    head = change(repo, config + "builds: ask\n")
    assert gate(repo, head, "--builds-approved") == 0
    original = receipt.read_bytes()
    assert gate(repo, head, reuse=False) == 1 and receipt.read_bytes() == original
    assert gate(repo, head) == 1 and calls.read_text() == "x"
    assert "ask the owner" in (work / "merge-gate.md").read_text(encoding="utf-8")
    head = change(repo, config.split("efficiency:")[0])
    for _ in range(2):
        assert gate(repo, head) == 0 and not receipt.exists()
    assert "efficiency.environment" in (work / "merge-gate.md").read_text(encoding="utf-8")
    head = change(repo, config)
    assert gate(repo, head) == 0 and receipt.exists()
    (repo / "untracked").touch()
    assert gate(repo, head) == 0 and not receipt.exists()
    (repo / "untracked").unlink()
    (repo / "README.md").write_text("dirty")
    assert gate(repo, head) == 1 and not receipt.exists()
    assert calls.read_text() == "xxxxxx"


def test_multiple_targets_invalidate_together(beside_project, tmp_path):
    b = beside_project
    records = b.records
    (records / "REVIEW.md").write_text("criteria")
    settings = (records / "sw-factory.yaml").read_text().replace("full: f", "full: " + json.dumps(counter()))
    settings += "\nefficiency:\n  environment: {sdk: '1'}\ntargets:\n  plugins/radio:\n    verify:\n      full: "
    config = records / "sw-factory.yaml"
    config.write_text(settings + json.dumps(counter("y")))
    run_git(records, "add", "sw-factory.yaml", "REVIEW.md")
    run_git(records, "commit", "-m", "settings")

    def reviewed():
        return ".@" + run_git(b.product, "rev-parse", "HEAD") + ", plugins/radio@" + run_git(b.radio, "rev-parse", "HEAD")

    calls = tmp_path / "calls"
    receipt = b.item.path / "full-verification.json"
    assert gate(records, reviewed()) == 0 and receipt.exists()
    assert gate(records, reviewed()) == 0 and calls.read_text() == "xy"
    run_git(records, "add", "sw-factory")
    run_git(records, "commit", "-m", "save work records")
    run_git(b.radio, "commit", "--allow-empty", "-m", "new head")
    assert gate(records, reviewed()) == 0 and calls.read_text() == "xyxy"
    run_git(records, "add", "sw-factory")
    run_git(records, "commit", "-m", "refresh evidence")
    assert gate(records, reviewed(), reuse=False) == 0 and not receipt.exists()
    change(records, settings + json.dumps(counter("z", "exit(1)")))
    assert gate(records, reviewed()) == 1 and calls.read_text() == "xyxyxyxz"
    assert not receipt.exists()


def test_drift_during_full_refuses_publication(case, capsys):
    repo, work, head, calls = case
    config = (repo / "sw-factory.yaml").read_text(encoding="utf-8")
    changed = counter("d", "Path('late').touch()")
    head = change(repo, config.replace(json.dumps(counter()), json.dumps(changed)))
    assert gate(repo, head) == 2
    assert calls.read_text() == "d" and not (work / "full-verification.json").exists()
    assert "changed" in capsys.readouterr().err


def test_competing_attempt_and_interruption(case, monkeypatch, capsys):
    from swfactory import sessions
    from swfactory.sessions import record_lock

    repo, work, head, calls = case
    receipt = work / "full-verification.json"
    assert gate(repo, head) == 0
    original = receipt.read_bytes()
    monkeypatch.setattr(sessions, "LOCK_TIMEOUT", 0.02)
    with record_lock(work, receipt):
        assert gate(repo, head, reuse=False) == 1
    assert "lock busy" in capsys.readouterr().err
    assert receipt.read_bytes() == original and calls.read_text() == "x"

    def interrupt(*args, **kwargs):
        raise KeyboardInterrupt()

    import subprocess
    run = subprocess.run

    def interrupt_full(command, *args, **kwargs):
        if command == counter():
            interrupt()
        return run(command, *args, **kwargs)

    monkeypatch.setattr(subprocess, "run", interrupt_full)
    with pytest.raises(KeyboardInterrupt):
        gate(repo, head, reuse=False)
    assert not receipt.exists()
    assert next(work.glob("*.inactive")).read_bytes() == original


def test_manual_evidence_and_failures(case):
    from swfactory.config import load_project_config
    from swfactory.locate import find_project
    from swfactory.mergegate import run_gate
    from swfactory.workitems import find_work_item
    from swfactory.full_verification import Evidence

    repo, work, head, calls = case
    note = work / "verify.md"
    note.write_text("VERIFY: PASS\nCommit: " + head)
    run_git(repo, "add", str(note))
    run_git(repo, "commit", "-m", "record")
    reviewed = run_git(repo, "rev-parse", "HEAD")
    assert gate(repo, reviewed, "--verified-by", str(note), "--verified-at", head, reuse=False) == 0
    assert not (work / "full-verification.json").exists() and not calls.exists()

    config = repo / "sw-factory.yaml"
    head = change(repo, config.read_text(encoding="utf-8").replace(
        json.dumps(counter()), json.dumps(counter("f", "import sys; print('failure'); sys.exit(3)"))))
    cfg = load_project_config(config)
    item = find_work_item(repo, "FEA-1")
    failed = []
    report = run_gate(repo, cfg, item, head, "checked", evidence=Evidence(find_project(repo), item, cfg),
                      capture=lambda status, output: failed.append((status, output.strip())))
    assert not report.ok and failed == [(3, b"failure")] and calls.read_text() == "f"


def test_valid_receipt_cannot_replace_review_or_target_checks(case):
    repo, work, head, calls = case
    assert gate(repo, head) == 0
    assert gate(repo, "0" * 40) == 1
    text = (work / "merge-gate.md").read_text(encoding="utf-8")
    assert "reviewed-commit: FAIL" in text and calls.read_text() == "x"


@pytest.mark.parametrize("loss", ["lead", "review"])
def test_lost_authority_prevents_receipt(git_repo, monkeypatch, capsys, loss):
    from test_factory_workflows import Project
    from test_owner_exception import commit_records

    project = Project(git_repo, monkeypatch, capsys, owned=True, layout="beside")
    with project.settings.open("a") as config:
        config.write("\nefficiency:\n  environment: {runtime: '2'}\n")
    commit_records(git_repo)
    verify = cli.run_gate_beside

    def change_during_gate(*args, **kwargs):
        result = verify(*args, **kwargs)
        assert result.ok and kwargs["evidence"].identity
        if loss == "lead":
            monkeypatch.delenv("SW_FACTORY_SESSION")
        else:
            project.output.write_text("VERDICT: CHANGES")
        return result

    monkeypatch.setattr(cli, "run_gate_beside", change_during_gate)
    assert project.gate("--reuse-full") == 1
    assert project.marker.read_text().splitlines() == ["1"]
    assert not project.report.exists()
    assert not (project.work / "full-verification.json").exists()


def test_pre_lookup_identity_changes_each_run_once(case, monkeypatch):
    from swfactory import full_verification as fv

    repo, work, head, calls = case
    assert gate(repo, head) == 0
    for index, (module, name, value) in enumerate([
        (fv, "_sources", lambda: "updated sources"),
        (fv.platform, "node", lambda: "other host"),
        (fv.sys, "version", "other runtime"),
    ], start=2):
        monkeypatch.setattr(module, name, value)
        assert gate(repo, head) == 0
        assert calls.read_text() == "x" * index
        assert "differ" in (work / "merge-gate.md").read_text(encoding="utf-8")
    assert gate(repo, head) == 0 and calls.read_text() == "xxxx"


def test_owned_gate_publishes_and_reuses(git_repo, monkeypatch, capsys):
    from test_factory_workflows import Project
    from test_owner_exception import commit_records

    project = Project(git_repo, monkeypatch, capsys, owned=True, layout="beside")
    with project.settings.open("a") as config:
        config.write("\nefficiency:\n  environment: {runtime: '2'}\n")
    commit_records(git_repo)
    assert project.gate("--reuse-full") == 0
    assert "saved full-verification.md" in project.report.read_text(encoding="utf-8")
    assert (project.work / "full-verification.json").exists()
    commit_records(git_repo)
    assert project.gate("--reuse-full") == 0
    assert project.marker.read_text().splitlines() == ["1"]
