"""Team selection and assignment history across host changes."""
import json
import subprocess
import shutil
from pathlib import Path

import pytest
import yaml

from swfactory import cli
from swfactory.config import load_project_config


def peer(name):
    return dict(id=name, provider="gemini", model=name, effort="high", rounds="all")


def project(tmp_path, **options):
    cfg = tmp_path / "sw-factory.yaml"
    cfg.write_text(yaml.safe_dump(dict(project="demo", approvers=["owner"], orchestration=options)))
    return load_project_config(cfg)


def test_existing_task_keeps_its_reviewers_after_handoff(tmp_path):
    from swfactory.assignments import freeze

    profiles = {app: {"reviewers": {"lens-correctness": [peer(app)]}} for app in ("codex", "claude")}
    cfg = project(tmp_path, profiles=profiles)
    work = tmp_path / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    first = freeze(work, cfg, "T2", 1, "openai", "openai", "a" * 40, ["lens-correctness"])
    later = freeze(work, cfg, "T2", 2, "claude", None, "b" * 40, ["lens-correctness"])
    new = freeze(work, cfg, "T3", 1, "claude", "claude", "b" * 40, ["lens-correctness"])
    assert first["roster"] == later["roster"]
    assert later["author"] == "openai"
    assert later["roster"]["lens-correctness"][1]["id"] == "codex"
    assert new["roster"]["lens-correctness"][1]["id"] == "claude"

@pytest.mark.parametrize("layout", ["in-repo", "beside"])
@pytest.mark.parametrize("host", ["openai", "claude"])
def test_preview_matches_assignment(tmp_path, layout, host, capsys, monkeypatch):
    from swfactory.assignments import freeze

    root = tmp_path / ".sw-factory" if layout == "beside" else tmp_path
    work = root / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    (root / "sw-factory.yaml").write_text(yaml.safe_dump(dict(
        project="demo", layout=layout, orchestration={"verification": "required"})))
    shutil.copyfile(Path(__file__).resolve().parents[2] / "templates/project/REVIEW.md", root / "REVIEW.md")
    monkeypatch.chdir(tmp_path)
    before = {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert cli.main(["role", "preview", "--host", host, "--author", host, "--round", "1", "--track", "feature"]) == 0
    plan = json.loads(capsys.readouterr().out)
    assert before == {p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file()}
    assert plan["roles"]["lens-security"][0]["applicability"] == "surface"
    assert not plan["proof"] and not plan["ready"]
    role = "lens-correctness"
    cfg = load_project_config(root / "sw-factory.yaml")
    saved = freeze(work, cfg, "T1", 1, host, host, "a" * 40, [role])
    member = saved["roster"][role][0]
    assert member.items() <= plan["roles"][role][0].items()
    successor = "claude" if host == "openai" else "openai"
    cmd = ["role", "resolve", role, "--host", successor, "--item", "FEA-1", "--artifact", "T1"]
    assert cli.main(cmd) == 0
    assert json.loads(capsys.readouterr().out)["resolved"]["vendor"] == member["provider"]
    assert cli.main([*cmd, "--author", successor]) != 0
    assert cli.main([*cmd[:-1], "../bad"]) != 0


def test_change_requires_recorded_reason_and_preserves_old_round(tmp_path):
    from swfactory.assignments import freeze, read_round

    work = tmp_path / "FEA-1-demo"
    work.mkdir()
    role = "doc-reviewer-b"
    first = freeze(work, project(tmp_path), "spec", 1, "openai", "openai", "a" * 64, [role], revision=1)
    cfg = project(tmp_path, profiles={"codex": {"reviewers": {role: [peer("extra")]}}})
    (work / "decisions.md").write_text("| D2 | today | owner: add a reviewer | extra perspective | |")
    for ref in (None, "D3"):
        with pytest.raises(ValueError, match="decision"):
            freeze(work, cfg, "spec", 2, "claude", None, "b" * 64, [role], decision=ref, revision=2)
    result = freeze(work, cfg, "spec", 2, "claude", None, "b" * 64, [role], decision="D2", revision=2)
    assert result["change"]["old"] == first["roster"]
    assert result["change"]["new"] == result["roster"]
    assert read_round(work, "spec", 1) == first
    with pytest.raises(ValueError, match="conflicts"):
        freeze(work, cfg, "spec", 3, "claude", "claude", "c" * 64, [role], revision=3)


def test_mixed_attribution_requires_owner(tmp_path):
    from swfactory.assignments import freeze, recover_author
    from swfactory.roles import profile_table

    cfg = project(tmp_path)
    work = tmp_path / "FEA-1-demo"
    work.mkdir()
    def git(*args):
        subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=test@example.org", *args],
                       cwd=work, check=True)

    git("init", "-q", str(tmp_path))
    for host in ("openai", "claude"):
        model = profile_table(cfg, host).roles["implementer"].bindings[host].model
        git("commit", "-q", "--allow-empty", "-m", "Change", "--trailer", "Factory-Work: FEA-1/T2",
            "--trailer", "Factory-Role: implementer", "--trailer", f"Factory-Model: {model} (high)")
        if host == "openai":
            assert recover_author(work, cfg, "T2") == (host, False)
    args = work, cfg, "T2", 1, "claude", "openai", "c" * 40, ["lens-correctness"]
    with pytest.raises(ValueError, match="decision"):
        freeze(*args)
    (work / "decisions.md").write_text("| D1 | today | owner: openai responsible | mixed commits | |")
    assert freeze(*args, decision="D1")["author"] == "openai"


def test_duplicate_primary_refused(tmp_path):
    from swfactory.assignments import freeze, team

    role = "lens-correctness"
    primary = team(project(tmp_path), "openai", "openai")["roles"][role]["resolved"]
    extra = dict(peer("extra"), provider=primary["vendor"], model=primary["model"])
    cfg = project(tmp_path, profiles={"codex": {"reviewers": {role: [extra]}}})
    with pytest.raises(ValueError, match="duplicates the primary"):
        freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, [role])

