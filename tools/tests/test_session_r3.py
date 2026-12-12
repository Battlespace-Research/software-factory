"""Regression checks for independent native voters, lead samples and handoff content."""
import json

import pytest

from swfactory import cli, session_cli
from swfactory.gitutil import run_git
from swfactory.locate import find_project
from swfactory.workitems import find_work_item
from test_cli_roster import review
from test_session_repair import settings
from test_sessions import _call_cli, _commit, identify, project, records


def prepare(work, monkeypatch, capsys, mode, owned):
    root = settings(work, "codex", mode, monkeypatch)
    run_git(root, "init", "-q")
    if owned:
        config = root / "sw-factory.yaml"
        config.write_text(config.read_text().replace("orchestration:\n", "orchestration:\n  ownership: true\n"))
        assert cli.main(["session", "acquire", "FEA-9", "--host", "codex", "--session", "supervisor",
                         "--project", str(root)]) == 0
        identify(monkeypatch, json.loads(capsys.readouterr().out)["run"], "supervisor")
    return root


@pytest.mark.parametrize("owned", [True, False])
def test_guarded_panel_records_relayed_change_but_observers_write_nothing(review, monkeypatch, capsys, owned):
    work, invoke, _ = review
    root = prepare(work, monkeypatch, capsys, "report", owned)
    assert invoke() == 0
    assert invoke("T1", "second") == 0
    meta = root.parent / "extract.json"
    meta.write_text(json.dumps(dict(thread_id="supervisor", model="after-dispatch", reasoningEffort="low",
                                    observed_at="2026-12-12T12:00:00Z", transcript="never-save",
                                    api_key="never-save")))
    monkeypatch.setenv("SW_FACTORY_LEAD_METADATA", str(meta))
    panel = ["panel", "combine", str(work), "--task", "T1", "--round", "1"]
    assert cli.main(panel) == 0
    folder = root / ".git/sw-factory/lead-evidence/FEA-9"
    saved = [json.loads(p.read_text()) for p in folder.glob("*.json")]
    actions = [entry for entry in saved if entry["action"] == "panel_combine"]
    assert len(actions) == 1
    entry = actions[0]["evidence"]
    assert entry["status"] == "unknown" and "model" in entry["discrepancies"]
    assert entry["observation"]["model"] == "after-dispatch" and entry["observed"]["model"] is None
    assert "never-save" not in json.dumps(actions)
    assert "after-dispatch" in capsys.readouterr().err
    assert not (work / "lead-evidence").exists()
    (work / "progress.md").write_text("Status: plan · open · next: build · updated 2026-10-20\n\n## Log\n",
                                      encoding="utf-8")
    assert cli.main(["work", "set-status", "FEA-9", "--stage", "review", "--state", "done", "--next", "wait",
                     "--note", "review complete", "--project", str(root)]) == 0
    before = {p.name: p.read_bytes() for p in folder.glob("*.json")}
    assert "work_set_status" in [json.loads(value)["action"] for value in before.values()]
    assert cli.main(["work", "status", "FEA-9", "--project", str(root)]) == 0
    if owned:
        assert cli.main(["session", "check", "FEA-9", "--project", str(root)]) == 0
        monkeypatch.setenv("SW_FACTORY_SESSION", "former")
        assert cli.main(panel) == 1
    assert {p.name: p.read_bytes() for p in folder.glob("*.json")} == before


@pytest.mark.parametrize("owned", [True, False])
@pytest.mark.parametrize("mode", ["off", "report"])
def test_one_native_session_cannot_fill_two_votes(review, monkeypatch, capsys, owned, mode):
    work, _, _ = review
    root = prepare(work, monkeypatch, capsys, mode, owned)
    assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
                     "--host", "openai", "--author", "claude", "--project", str(root)]) == 0
    for name, worker, suffix in (("primary", "reviewer-A", ""), ("second", "reviewer-B", "--second")):
        keys = ["FEA-9", "--assignment", f"T1:r1:lens-correctness:{name}", "--project", str(root)]
        if owned:
            assert cli.main(["session", "begin", *keys]) == 0
        native = ["role", "evidence", *keys, "--phase"]
        if name == "second":
            assert cli.main([*native, "start", "--session", "reviewer-A"]) == 1
            assert not list((work / "assignments/T1/r1/lens-correctness--second").glob("attempt-*.json"))
        assert cli.main([*native, "start", "--session", worker]) == 0
        out = work / f"reviews/T1-r1-correctness{suffix}.md"
        out.parent.mkdir(exist_ok=True)
        out.write_text("VERDICT: PASS")
        assert cli.main([*native, "finish", "--session", worker]) == 0
        if owned:
            assert cli.main(["session", "end", *keys]) == 0
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 0


@pytest.mark.parametrize("layout", ["in-repo", "beside"])
@pytest.mark.parametrize("kind", ["staged", "unstaged", "untracked"])
def test_target_map_detects_further_changes_in_second_target(layout, kind, project, records, monkeypatch, capsys):
    root = records
    if layout == "beside":
        root = records.parent / "product"
        root.mkdir()
        cfg = records / "sw-factory.yaml"
        cfg.write_text(cfg.read_text() + "layout: beside\nproduct_root: ../product\n")
    rows = []
    for name in ("one", "two"):
        run_git(root, "init", "-q", name)
        repo = root / name
        (repo / "source").write_text("first")
        _commit(repo)
        branch = run_git(repo, "branch", "--show-current")
        sha = run_git(repo, "rev-parse", "HEAD")
        rows.append(f"- {{path: {name}, branch: {branch}, base: base, start: {sha}}}\n")
    (project / "targets.yaml").write_text("".join(rows))
    file = repo / ("new" if kind == "untracked" else "source")
    file.write_text("second")
    if kind == "staged":
        run_git(repo, "add", ".")
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "same") == 0
    identify(monkeypatch, json.loads(capsys.readouterr().out)["run"])
    assert _call_cli(records, "release", "--note", "handoff") == 0
    file.write_text("third")
    if kind == "staged":
        run_git(repo, "add", ".")
    assert _call_cli(records, "acquire", "--host", "claude", "--session", "new") == 1
    assert "target_state" in capsys.readouterr().err


def test_native_tester_job_digest_is_ephemeral(project, records, monkeypatch):
    from swfactory.sessions import Session, job_digest

    session = Session(records, "FEA-1")
    identify(monkeypatch, session.acquire("codex", "same")["run"])
    key = "T1:r1:tester:tester-1"
    session.begin(key, lambda _: {"output": str(project / "result.md"), "target": "one"})
    with session.mutation(native=key) as lead:
        assert lead.get("native_job_digest") == job_digest({"output": str(project / "result.md"), "target": "one"})
    status = session.status()
    assert "native_job_digest" not in status["owner"]
    assert lead["native_job_digest"] == status["jobs"][key]["digest"]


@pytest.mark.parametrize("owned", [True, False])
def test_gate_observation_does_not_modify_checked_tree_or_invalidate_job(review, monkeypatch, capsys, owned):
    from types import SimpleNamespace

    work, _, _ = review
    root = prepare(work, monkeypatch, capsys, "report", owned)
    _commit(root)
    paths = find_project(root)
    item = find_work_item(root, "FEA-9")
    session = session_cli.checked_session(paths, item) if owned else None
    args = SimpleNamespace()
    if not session:
        from swfactory.config import load_project_config
        session_cli.check_unowned(load_project_config(root / "sw-factory.yaml"), args)

    def handler(request):
        from contextlib import nullcontext
        with request.gate_job.publish() if owned else nullcontext():
            session_cli.record_lead(paths, item, request, session, "gate_publish")
        return 0

    assert session_cli.gate(args, paths, item, session, handler) == 0
    entries = [json.loads(p.read_text()) for p in (root / ".git/sw-factory/lead-evidence/FEA-9").glob("*.json")]
    assert {row["action"] for row in entries} == {"gate_start", "gate_publish"}
    assert not run_git(root, "status", "--porcelain")
    assert all("supervisor" not in json.dumps(row) for row in entries)
