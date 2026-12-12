"""T1 review regressions. Check refusal against files and refs in both layouts."""
import json
from pathlib import Path

import pytest

from swfactory import assignments, cli
from swfactory.config import load_project_config, profile_table
from swfactory.gitutil import run_git
from swfactory.targets import TargetState, write_targets


@pytest.fixture
def setup(tmp_path):
    def make(layout="in-repo", opted=True):
        records = tmp_path if layout == "in-repo" else tmp_path / ".sw-factory"
        work = records / "sw-factory/work/FEA-1-demo"
        work.mkdir(parents=True)
        run_git(tmp_path, "init", "-q")
        if records != tmp_path:
            run_git(records, "init", "-q")
        (records / "sw-factory.yaml").write_text(
            f"project: demo\nlayout: {layout}\n" + ("orchestration:\n  ownership: true\n" if opted else ""))
        (records / "REVIEW.md").write_text(
            "---\nlenses: [correctness]\ntracks:\n  feature: [correctness]\n---\n## Lens: correctness\n- Check.\n")
        (work / "progress.md").write_text("pending")
        return records, work
    return make


@pytest.mark.parametrize("layout", ["in-repo", "beside"])
def test_guarded_commands_leave_files_and_refs_unchanged(setup, layout, tmp_path, monkeypatch, capsys):
    records, work = setup(layout)
    monkeypatch.delenv("SW_FACTORY_SESSION", raising=False)
    monkeypatch.delenv("SW_FACTORY_RUN", raising=False)
    commands = [
        "work set-status FEA-1 --stage review --state done --next wait --note trial",
        "approve FEA-1 spec --rev 1 --approver Alice --quote yes --commit a",
        "target start FEA-1 .", "target finish FEA-1 .", "target check FEA-1 . --fix", "gate FEA-1 --spot-check trial",
    ]
    argv = [cmd.split() + ["--project", str(records / "sw-factory.yaml")] for cmd in commands]
    argv.append(["panel", "combine", str(work), "--task", "T1", "--round", "1"])

    def snapshot():
        return ({p: p.read_bytes() for p in tmp_path.rglob("*") if p.is_file() and ".git" not in p.parts},
                [(run_git(repo, "for-each-ref"), run_git(repo, "symbolic-ref", "HEAD"))
                 for repo in {tmp_path, records}])

    baseline = snapshot()
    for args in argv:
        assert cli.main(args) == 1, args
        assert "SW_FACTORY" in capsys.readouterr().err
        assert snapshot() == baseline


@pytest.mark.parametrize("layout", ["in-repo", "beside"])
def test_legacy_reaches_handler_and_preview_accepts_settings_file(setup, layout, capsys):
    records, work = setup(layout, opted=False)
    cfg = records / "sw-factory.yaml"
    assert cli.main(["approve", "FEA-1", "spec", "--rev", "1", "--approver", "Alice",
                     "--quote", "yes", "--commit", "a", "--project", str(cfg)]) == 0
    assert (work / "approvals/spec-rev1.md").exists()
    capsys.readouterr()
    cfg.write_text(cfg.read_text() + "orchestration: {}\n")
    previews = []
    for selector in (records, cfg):
        assert cli.main(["role", "preview", "--host", "openai", "--author", "openai", "--round", "1",
                         "--track", "feature", "--project", str(selector)]) == 0
        previews.append(json.loads(capsys.readouterr().out))
    assert previews[0] == previews[1]
    assert cli.main(["role", "resolve", "lens-correctness", "--host", "openai", "--item", "FEA-1",
                     "--project", str(cfg)]) == 2
    assert "--item and --artifact" in capsys.readouterr().err


def test_current_main_and_frozen_reviewer(setup):
    records, work = setup()
    cfg = load_project_config(records / "sw-factory.yaml")
    row = assignments.freeze(work, cfg, "T1", 1, "openai", "openai", "a" * 40, ["lens-correctness"])
    lead = assignments.contextual_role(work, cfg, "T1", "implementer", "claude", None, False)
    assert lead.run_as == "main" and lead.vendor == "claude"
    reviewer = assignments.contextual_role(work, cfg, "T1", "lens-correctness", "claude", None, False)
    assert reviewer.model == row["roster"]["lens-correctness"][0]["model"]
    with pytest.raises((OSError, ValueError)):
        assignments.contextual_role(work, cfg, "T1", "lens-correctness", "claude", None, False, "missing")


def test_find_author_on_non_current_branch(setup):
    records, work = setup()
    cfg = load_project_config(records / "sw-factory.yaml")
    model = profile_table(cfg, "openai").roles["implementer"].bindings["openai"].model

    def git(*args):
        return run_git(records, "-c", "user.name=Tester", "-c", "user.email=tests@example.org", *args)

    git("commit", "--allow-empty", "-qm", "Base")
    git("switch", "-q", "-c", "work")
    git("commit", "--allow-empty", "-qm", "Change", "--trailer", "Factory-Work: FEA-1/T2",
        "--trailer", "Factory-Role: implementer", "--trailer", f"Factory-Model: {model} (high)")
    git("switch", "-q", "-")
    assert assignments.recover_author(work, cfg, "T2") == ("openai", False)


@pytest.mark.parametrize("layout", ["in-repo", "beside"])
@pytest.mark.parametrize("artifact", ["T2", "spec"])
def test_unattributed_commit_needs_artifact_specific_decision(setup, tmp_path, layout, artifact):
    records, work = setup(layout)
    settings = records / "sw-factory.yaml"
    settings.write_text(settings.read_text() + "approvers: [owner]\n")
    cfg = load_project_config(settings)
    repo = records if artifact == "spec" else tmp_path

    def commit(subject):
        run_git(repo, "-c", "user.name=Test", "-c", "user.email=test@example.org",
                "-c", "commit.gpgsign=false", "commit", "-qm", subject, "--allow-empty")

    commit("An unrelated base commit")
    commit("FEA-11/T2 and FEA-1/T20 are different tasks")
    (work / "spec.md").write_text("New uncommitted document")
    assert assignments.recover_author(work, cfg, artifact) == (None, False)
    if artifact == "spec":
        run_git(work, "add", "--", "spec.md")
        commit("First specification")
    else:
        commit("FEA-1/T2: implement the task")
    assert assignments.recover_author(work, cfg, artifact) == (None, True)
    identity = "a" * (64 if artifact == "spec" else 40)
    options = {"revision": 1} if artifact == "spec" else {}
    role = "doc-reviewer-b" if artifact == "spec" else "lens-correctness"
    args = work, cfg, artifact, 1, "claude", "openai", identity, [role]
    with pytest.raises(ValueError, match="decision"):
        assignments.freeze(*args, **options)
    decision = work / "decisions.md"
    decision.write_text("| D1 | today | owner: author T20 openai | verified | |")
    with pytest.raises(ValueError, match="author"):
        assignments.freeze(*args, decision="D1", **options)
    decision.write_text(f"| D1 | today | owner: author {artifact} openai | verified | |")
    assert assignments.freeze(*args, decision="D1", **options)["author"] == "openai"


def test_initial_factory_template_does_not_imply_an_earlier_author(setup):
    records, work = setup()
    cfg = load_project_config(records / "sw-factory.yaml")
    spec = work / "spec.md"
    spec.write_text("# FEA-1 spec: sample\n\nStatus: rev 1 · 0 review rounds · not approved\n", encoding="utf-8")
    run_git(work, "add", "spec.md")
    run_git(work, "-c", "user.name=Test", "-c", "user.email=test@example.org", "-c", "commit.gpgsign=false",
            "commit", "-qm", "FEA-1: open work item", "-m", "Factory-Work: FEA-1")
    spec.write_text("The first draft is still uncommitted")
    assert assignments.recover_author(work, cfg, "spec") == (None, False)


def test_target_identity_requires_complete_map(setup):
    records, work = setup("beside")
    cfg = load_project_config(records / "sw-factory.yaml")
    write_targets(work, [TargetState(name, "work", "main", "b" * 40) for name in (".", "sub")])
    for wrong in ("a" * 40, ".@" + "a" * 40, ".@" + "a" * 40 + ", unexpected@" + "b" * 40):
        with pytest.raises(ValueError):
            assignments.freeze(work, cfg, "T1", 1, "openai", "openai", wrong, ["lens-correctness"])
