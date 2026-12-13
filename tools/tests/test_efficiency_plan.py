"""Selection is read-only and scoped to a declared group, even in nested repositories."""
import json
import shutil

import pytest

from swfactory import cli
from swfactory.gitutil import run_git
from swfactory.targets import TargetState, write_targets


def project(repo, beside=False):
    records = repo / ".sw-factory" if beside else repo
    work = records / "sw-factory/work/FEA-1-example"
    work.mkdir(parents=True)
    (records / "sw-factory.yaml").write_text(
        "version: 1\nproject: demo\napprovers: [owner]\nverify: {quick: fast, full: all}\n"
        + ("layout: beside\nproduct_root: ..\n" if beside else ""), encoding="utf-8")
    return work


def group(*targets):
    row = dict(paths=["*"], checks=[dict(target=t, command="check") for t in targets])
    return dict(task="T1", parts=[dict(name="T1.1", **row)], focus=[row],
                risk=dict(complexity="low", impact="low", shared=False))


def select(work, data, capsys, *, local=False, error=False):
    path = work / "input.json"
    path.write_text(json.dumps(data), encoding="utf-8")
    args = [] if local else ["--project", str(work.parents[2])]
    code = cli.main(["efficiency", "plan", "FEA-1", "--input", str(path), *args])
    out, err = capsys.readouterr()
    if error:
        assert code == 2 and err and not out
        return
    assert code == 0, err
    return json.loads(out)


def test_same_command_two_targets(git_repo, capsys):
    repo = git_repo
    shutil.copytree(repo, repo / "child", ignore=shutil.ignore_patterns("child"))
    work = project(repo, True)
    head = run_git(repo, "rev-parse", "HEAD")
    write_targets(work, [TargetState(t, "main", "main", head) for t in (".", "child")])
    for target in (repo, repo / "child"):
        (target / "README.md").write_text("changed")
    result = select(work, group(".", "child"), capsys)
    assert not result["gaps"]
    assert set(result["coverage"]) == {"README.md", "child/README.md"}
    assert [(c["target"], c["command"], len(c["reasons"])) for c in result["checks"]] == [
        (".", "check", 2), ("child", "check", 2), (".", "fast", 1), ("child", "fast", 1)]


def test_layers_permissions_and_reselection(git_repo, capsys, monkeypatch):
    repo = git_repo
    work = project(repo)
    run_git(repo, "add", "sw-factory.yaml")
    run_git(repo, "commit", "-m", "settings")
    start = run_git(repo, "rev-parse", "HEAD")
    monkeypatch.chdir(repo)
    data = group(".")
    empty = select(work, data, capsys, local=True)
    assert empty["gaps"] and empty["level"] == "lightweight"
    run_git(repo, "switch", "-c", "topic")
    run_git(repo, "mv", "README.md", "new.md")
    run_git(repo, "commit", "-m", "rename")
    middle = run_git(repo, "rev-parse", "HEAD")
    run_git(repo, "mv", "new.md", "staged.md")
    (repo / "staged.md").unlink()
    (repo / "extra").write_text("pending")
    data.update(quick_decision="D01", parallel=True)
    decision = work / "decisions.md"
    decision.write_text("| D01 | date | owner: use focused checks for FEA-1 | approved | |\n")
    before = run_git(repo, "status", "--porcelain")
    result = select(work, data, capsys)
    assert result["base"] == {".": start} and result["heads"] == {".": middle}
    assert result["schedule"] == "parallel" and not result["gaps"]
    assert set(result["coverage"]) == {"README.md", "new.md", "staged.md", "extra"}
    assert [c["command"] for c in result["checks"]] == ["check"]
    assert run_git(repo, "status", "--porcelain") == before
    for name in ("progress.md", "timing.jsonl", "efficiency/T1-r1-plan.json"):
        (work / name).parent.mkdir(exist_ok=True)
        (work / name).write_text(json.dumps(result))
    assert select(work, data, capsys) == result
    data["base"] = {".": middle}
    assert "README.md" not in select(work, data, capsys)["coverage"]
    for bad in ("| D01 | date | owner: use focused checks for FEA-2 | reason | |",
                decision.read_text() + "| D02 | date | owner: revoke | changed | D01 |"):
        decision.write_text(bad)
        assert select(work, data, capsys)["checks"][1]["command"] == "fast"


def test_gaps_and_level(git_repo, capsys):
    work = project(git_repo)
    data = group(".")
    data["parts"].append(dict(data["parts"][0], name="T1.2", paths=["missing"]))
    data["focus"] = []
    data["quick_decision"] = "D01"
    (work / "decisions.md").write_text("| D01 | date | owner: use focused checks for FEA-1 | yes | |")
    result = select(work, data, capsys)
    assert result["level"] == "standard" and result["schedule"] == "serial"
    assert len(result["gaps"]) >= 2 and result["checks"][0]["command"] == "fast"
    for risk in (None, {}, dict(complexity="low", impact="low", shared=0),
                 dict(complexity="low", impact="high", shared=False)):
        result = select(work, dict(data, risk=risk), capsys)
        assert result["level"] == "comprehensive" and result["reasons"]
    for base in ({}, {".": "f" * 40}):
        result = select(work, dict(data, base=base), capsys)
        assert result["gaps"] and result["base"]["."] is None
    for bad in (dict(base=[]), dict(base={".": "123"}), dict(parts=[]), dict(parallel=1),
                dict(focus=[{}]), dict(task="../T1"), dict(parts=data["parts"] * 2)):
        select(work, dict(data, **bad), capsys, error=True)


def test_unknown_history_and_selective_quick(git_repo, capsys):
    repo = git_repo
    shutil.copytree(repo, repo / "child", ignore=shutil.ignore_patterns("child"))
    work = project(repo, True)
    config = work.parents[2] / "sw-factory.yaml"
    settings = config.read_text()
    config.write_text(settings + "targets:\n  child:\n    verify: {quick: local}\n")
    head = run_git(repo, "rev-parse", "HEAD")
    states = [TargetState(t, "main", "main", head) for t in (".", "child")]
    write_targets(work, states)
    (repo / "child/file.py").write_text("x")
    data = group("child")
    data["focus"].append(dict(paths=["child/*.py"], checks=[dict(target="child", command="other")]))
    result = select(work, data, capsys)
    assert result["coverage"] == {"child/file.py": {"parts": ["T1.1"], "focus": [0, 1]}}
    assert [c["command"] for c in result["checks"]] == ["check", "other", "local"]
    data["focus"][0]["paths"] = ["CHILD/*"]
    assert select(work, data, capsys)["coverage"]["child/file.py"]["focus"] == [1]
    tree = run_git(repo, "rev-parse", "HEAD^{tree}")
    newer = run_git(repo, "commit-tree", tree, "-p", head, "-m", "future")
    data["base"] = {".": newer, "child": head}
    stale = select(work, data, capsys)
    assert stale["gaps"] and stale["base"]["."] is None
    assert [c["command"] for c in stale["checks"]] == ["other", "fast", "local", "check"]
    config.write_text(settings.replace("quick: fast, ", ""))
    select(work, data, capsys, error=True)


def test_bad_inputs_cannot_run_commands(git_repo, capsys):
    work = project(git_repo)
    data = group(".")
    marker = git_repo / "marker"
    data["parts"][0]["checks"][0]["command"] = "echo bad > marker"
    result = select(work, data, capsys)
    assert result["checks"][0]["command"] == "echo bad > marker" and not marker.exists()
    for bad in ("", None, [], "other"):
        data["parts"][0]["checks"][0]["target"] = bad
        select(work, data, capsys, error=True)


def test_exact_reasons_with_and_without_permission(git_repo, capsys):
    work = project(git_repo)
    data = group(".")
    data["parts"][0]["checks"][0]["command"] = "fast"
    data["focus"] *= 2
    result = select(work, data, capsys)
    assert result["checks"] == [dict(target=".", command="fast", reasons=["focus 0", "focus 1", "quick", "T1.1"])]
    (work / "decisions.md").write_text("| D01 | date | owner: use focused checks for FEA-1 | yes | |")
    result = select(work, dict(data, quick_decision="D01"), capsys)
    assert result["checks"] == [dict(target=".", command="fast", reasons=["focus 0", "focus 1", "T1.1"])]


def test_missing_inputs(git_repo, capsys):
    project(git_repo, True)
    assert cli.main(["efficiency", "plan", "FEA-1", "--project", str(git_repo),
                     "--input", str(git_repo / "absent.json")]) == 2
    out, err = capsys.readouterr()
    assert "absent.json" in err and not out
    missing = git_repo / "input.json"
    missing.write_text(json.dumps(group(".")))
    assert cli.main(["efficiency", "plan", "FEA-1", "--project", str(git_repo),
                     "--input", str(missing)]) == 2
    assert "no recorded targets" in capsys.readouterr().err
