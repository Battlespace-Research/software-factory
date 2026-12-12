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
    lead = plan["roles"]["author"][0]
    assert lead["gaps"] == ["model", "effort"]
    assert bool(lead["sources"]) == (host == "openai")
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
    from swfactory.assignments import change_text, freeze, read_round, members, team

    work = tmp_path / "FEA-1-demo"
    work.mkdir()
    role = "doc-reviewer-b"
    first = freeze(work, project(tmp_path), "spec", 1, "openai", "openai", "a" * 64, [role], revision=1)
    cfg = project(tmp_path, profiles={"codex": {"reviewers": {role: [peer("extra")]}}})
    policy = team(cfg, "openai", "openai")
    proposal = dict(first, round=2, policy=policy, roster={role: members(policy, role)})
    text = change_text(first, proposal)
    (work / "decisions.md").write_text(f"| D2 | today | owner: {text} | extra perspective | |")
    for ref in ("D3", "invalid"):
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
    (work / "decisions.md").write_text("| D1 | today | owner: author T2 openai | mixed commits | |")
    assert freeze(*args, decision="D1")["author"] == "openai"


def test_duplicate_primary_refused(tmp_path):
    from swfactory.assignments import freeze, team

    role = "lens-correctness"
    primary = team(project(tmp_path), "openai", "openai")["roles"][role]["resolved"]
    extra = dict(peer("extra"), provider=primary["vendor"], model=primary["model"])
    cfg = project(tmp_path, profiles={"codex": {"reviewers": {role: [extra]}}})
    with pytest.raises(ValueError, match="duplicates the primary"):
        freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, [role])

def test_new_project_before_first_commit(tmp_path):
    from swfactory.assignments import freeze

    cfg = project(tmp_path)
    work = tmp_path / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    row = freeze(work, cfg, "spec", 1, "openai", "openai", "a" * 64, ["doc-reviewer-b"], revision=1)
    assert row["author"] == "openai"

def test_beside_author_only_in_product(tmp_path):
    from swfactory.assignments import freeze
    from swfactory.roles import profile_table

    records = tmp_path / ".sw-factory"
    work = records / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    settings = records / "sw-factory.yaml"
    settings.write_text("project: demo\nlayout: beside\norchestration: {}\n")
    cfg = load_project_config(settings)
    model = profile_table(cfg, "openai").roles["implementer"].bindings["openai"].model
    for repo in (tmp_path, records):
        subprocess.run(["git", "init", "-q"], cwd=repo, check=True)
    subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=test@example.org",
                    "commit", "-q", "--allow-empty", "-m", "Change", "--trailer", "Factory-Work: FEA-1/T2",
                    "--trailer", "Factory-Role: implementer", "--trailer", f"Factory-Model: {model} (high)"],
                   cwd=tmp_path, check=True)
    role = "lens-correctness"
    cmd = ["role", "resolve", role, "--project", str(tmp_path), "--item", "FEA-1", "--artifact", "T2",
           "--host", "claude"]
    assert cli.main(cmd) == 0
    assert cli.main([*cmd, "--author", "claude"]) != 0
    saved = freeze(work, cfg, "T2", 1, "claude", None, ".@" + "a" * 40, [role])
    assert saved["author"] == saved["policy"]["origin"] == "openai"


def test_change_for_new_work_does_not_stop_existing_rounds(tmp_path):
    from swfactory.assignments import freeze

    role = "lens-correctness"
    original = freeze(tmp_path, project(tmp_path), "T1", 1, "openai", "openai", "a" * 40, [role])
    changed = project(tmp_path, profiles={"codex": {"reviewers": {role: [peer("new")]}}})
    kept = freeze(tmp_path, changed, "T1", 2, "claude", None, "b" * 40, [role])
    new = freeze(tmp_path, changed, "T2", 1, "openai", "openai", "b" * 40, [role])
    assert kept["policy"] == original["policy"] != new["policy"]
    assert kept["roster"] == original["roster"] != new["roster"]


def test_run_refuses_before_launch_and_requires_complete_context(tmp_path, monkeypatch):
    project(tmp_path)
    monkeypatch.chdir(tmp_path)
    cmd = ["role", "resolve", "lens-correctness", "--host", "openai", "--item", "FEA-1"]
    assert cli.main(cmd) != 0
    output = tmp_path / "out.md"
    assert cli.main(["role", "run", "tester", "--host", "openai", "--prompt", "sw-factory.yaml",
                     "--out", str(output)]) != 0
    assert not output.exists()
    (tmp_path / "sw-factory.yaml").write_text("project: demo\n")
    assert cli.main([*cmd, "--artifact", "T1"]) != 0
    (tmp_path / "sw-factory.yaml").write_text("project: [bad\n")
    assert cli.main(cmd[:-2]) == 0


def test_explicit_author_needs_matching_decision(tmp_path, monkeypatch):
    work = tmp_path / "sw-factory/work/FEA-1-demo"
    (work / "reviews").mkdir(parents=True)
    (work / "reviews/T1-r1-panel.md").write_text("prior review")
    project(tmp_path)
    monkeypatch.chdir(tmp_path)
    cmd = ["role", "resolve", "lens-correctness", "--host", "claude", "--item", "FEA-1", "--artifact", "T1",
           "--author", "openai"]
    assert cli.main(cmd) != 0
    decision = work / "decisions.md"
    for who, author, reason in [("other", "openai", "prior"), ("owner", "claude", "prior"), ("owner", "openai", "")]:
        decision.write_text(f"| D1 | today | {who}: author T1 {author} | {reason} | |")
        assert cli.main(cmd + ["--decision", "D1"]) != 0
    decision.write_text("| D1 | today | owner: author T1 openai | prior work | |")
    assert cli.main(cmd + ["--decision", "D1"]) == 0
    assert not (work / "assignments").exists()

def test_ambiguous_trailers_and_old_round_filenames(tmp_path):
    from swfactory.assignments import latest, recover_author
    from swfactory.roles import profile_table

    project_cfg = project(tmp_path)
    work = tmp_path / "sw-factory/work/FEA-1-demo"
    folder = work / "assignments/T1"
    folder.mkdir(parents=True)
    for filename in ("r-old.json", "r01.json"):
        (folder / filename).write_text("{}")
    assert latest(work, "T1") is None
    subprocess.run(["git", "init", "-q"], cwd=tmp_path, check=True)
    bindings = profile_table(project_cfg, "openai").roles["implementer"].bindings
    subprocess.run(["git", "-c", "user.name=Tester", "-c", "user.email=test@example.org",
                    "commit", "-q", "--allow-empty", "-m", "Change", "--trailer", "Factory-Work: FEA-1/T1",
                    "--trailer", "Factory-Role: implementer",
                    "--trailer", f"Factory-Model: {bindings['openai'].model} (high)",
                    "--trailer", f"Factory-Model: {bindings['claude'].model} (high)"],
                   cwd=tmp_path, check=True)
    assert recover_author(work, project_cfg, "T1") == (None, True)


def test_post_handoff_tester_cannot_override_author(tmp_path, monkeypatch):
    from swfactory.assignments import freeze

    work = tmp_path / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    freeze(work, project(tmp_path), "T2", 1, "openai", "openai", "a" * 40, ["lens-correctness"])
    monkeypatch.chdir(tmp_path)
    assert cli.main(["role", "resolve", "tester", "--host", "claude", "--item", "FEA-1", "--artifact", "T2",
                     "--author", "claude"]) != 0


@pytest.mark.parametrize("artifact,identity,revision", [
    ("T2", "HEAD", None), ("T2", "a@" + "c" * 40 + ", b@foo", None),
    ("spec", "a" * 64, None), ("plan", "bogus", 2), ("plan", "b" * 64, 0),
])
def test_bad_identity(tmp_path, artifact, identity, revision):
    from swfactory.assignments import freeze

    with pytest.raises(ValueError):
        freeze(tmp_path, project(tmp_path), artifact, 1, "claude", "openai", identity, ["lens-spec"], revision=revision)


def test_reuse_of_decision_refused(tmp_path):
    from swfactory.assignments import change_text, freeze

    cfg = project(tmp_path)
    first = freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, ["lens-spec"])
    text = change_text(first, dict(first, round=2))
    (tmp_path / "decisions.md").write_text(f"| D2 | today | owner: {text} | confirm current roster | |")
    freeze(tmp_path, cfg, "T1", 2, "openai", "openai", "a" * 40, ["lens-spec"], decision="D2")
    with pytest.raises(ValueError, match="used"):
        freeze(tmp_path, cfg, "T1", 3, "openai", "openai", "b" * 40, ["lens-spec"], decision="D2")


def test_write_failure_cleans_up(tmp_path, monkeypatch):
    from swfactory.assignments import freeze

    def fail(*args, **kwargs):
        raise OSError("disk full")

    monkeypatch.setattr(json, "dump", fail)
    with pytest.raises(OSError, match="disk full"):
        freeze(tmp_path, project(tmp_path), "T1", 1, "openai", "openai", "a" * 40, ["lens-spec"])
    assert not list((tmp_path / "assignments/T1").iterdir())
