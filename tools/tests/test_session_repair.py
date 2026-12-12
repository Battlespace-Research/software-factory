"""Lead observations, native receipts and product changes across handoff."""
import json
from types import SimpleNamespace

import pytest

from swfactory import cli
from swfactory.gitutil import run_git
from test_cli_roster import review
from test_sessions import _call_cli, _commit, identify, records, project


def settings(work, host, mode, monkeypatch):
    root = work.parents[2]
    config = root / "sw-factory.yaml"
    config.write_text(config.read_text().replace("orchestration:\n", f"orchestration:\n  verification: {mode}\n"))
    monkeypatch.setenv("SW_FACTORY_HOST", host)
    monkeypatch.setenv("SW_FACTORY_SESSION", "supervisor")
    return root


@pytest.mark.parametrize("mode", ["report", "off"])
def test_gemini_cannot_be_submitted_as_native(review, monkeypatch, mode):
    work, _, _ = review
    root = settings(work, "codex", mode, monkeypatch)
    config = root / "sw-factory.yaml"
    config.write_text(config.read_text().replace("provider: openai", "provider: gemini"))
    assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
                     "--host", "openai", "--author", "openai", "--project", str(root)]) == 0
    args = ["role", "evidence", "FEA-9", "--assignment", "T1:r1:lens-correctness:second",
            "--project", str(root), "--session", "helper"]
    for phase in ("start", "finish"):
        assert cli.main([*args, "--phase", phase]) == 1
    assert not (work / "assignments/T1/reports").exists()
    assert not (work / "assignments/T1/r1").exists()
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 2


@pytest.mark.parametrize("mode", ["report", "off"])
@pytest.mark.parametrize("owned", [True, False])
def test_native_claude_receipt_credits_only_matching_worker(review, mode, owned, monkeypatch, capsys):
    work, _, _ = review
    root = settings(work, "claude", mode, monkeypatch)
    if owned:
        config = root / "sw-factory.yaml"
        config.write_text(config.read_text().replace("orchestration:\n", "orchestration:\n  ownership: true\n"))
        run_git(root, "init", "-q")
        assert cli.main(["session", "acquire", "FEA-9", "--host", "claude", "--session", "supervisor",
                         "--project", str(root)]) == 0
        identify(monkeypatch, json.loads(capsys.readouterr().out)["run"], "supervisor")
    assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
                     "--host", "claude", "--author", "openai", "--project", str(root)]) == 0
    key = "T1:r1:lens-correctness:primary"
    args = ["role", "evidence", "FEA-9", "--assignment", key, "--project", str(root)]
    if owned:
        assert cli.main(["session", "begin", "FEA-9", "--assignment", key, "--project", str(root)]) == 0
    meta = root.parent / "lead.json"

    def relay(model):
        if mode == "report":
            meta.write_text(json.dumps(dict(thread_id="supervisor", model=model, reasoningEffort="high",
                                            observed_at="2026-12-12T12:00:00Z")))
            monkeypatch.setenv("SW_FACTORY_LEAD_METADATA", str(meta))

    relay("native-start")
    start = [*args, "--phase", "start", "--session", "helper"]
    assert cli.main(start) == 0
    assert cli.main(start) == 1
    out = work / "reviews/T1-r1-correctness.md"
    out.parent.mkdir(exist_ok=True)
    out.write_text("VERDICT: PASS")
    relay("native-finish")
    finish = [*args, "--phase", "finish", "--session"]
    assert cli.main([*finish, "another"]) != 0
    assert cli.main([*finish, "helper"]) == 0
    assert cli.main([*finish, "helper"]) != 0
    if owned:
        assert cli.main(["session", "end", "FEA-9", "--assignment", key, "--project", str(root)]) == 0
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 0
    if mode == "off":
        assert not list((work / "assignments").rglob("attempt-*.json"))
    else:
        attempt = json.loads((work / "assignments/T1/r1/lens-correctness--primary/attempt-1.json").read_bytes())
        assert attempt["lead_start"]["observation"]["model"] == "native-start"
        assert attempt["lead_finish"]["observation"]["model"] == "native-finish"


@pytest.mark.parametrize("layout", ["in-repo", "beside"])
@pytest.mark.parametrize("change", ["commit", "dirty", "branch", "dirty-again", "unrelated"])
def test_root_product_is_checked_independently(layout, change, project, records, monkeypatch, capsys):
    root = records
    if layout == "beside":
        root = records.parent / "product"
        run_git(records.parent, "init", "-q", str(root))
        cfg = records / "sw-factory.yaml"
        cfg.write_text(cfg.read_text() + "layout: beside\nproduct_root: ../product\n")
        _commit(records)
    source = root / "product.txt"
    source.write_text("first")
    _commit(root)
    if change == "dirty-again":
        source.write_text("intermediate")
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "same") == 0
    identify(monkeypatch, json.loads(capsys.readouterr().out)["run"])
    assert _call_cli(records, "release", "--note", "handoff") == 0
    if change == "branch":
        run_git(root, "switch", "-q", "-c", "other")
    elif change == "unrelated":
        other = project.parent / "FEA-7-side"
        other.mkdir()
        (other / "progress.md").write_text("elsewhere")
        _commit(records)
    else:
        source.write_text("second")
        if change == "commit":
            _commit(root)
    result = _call_cli(records, "acquire", "--host", "claude", "--session", "successor")
    assert result == (0 if change == "unrelated" else 1)


@pytest.mark.parametrize("layout", ["beside", "in-repo"])
@pytest.mark.parametrize("owned", [False, True])
def test_lead_reports_are_retained_at_dispatch_and_completion(review, monkeypatch, tmp_path_factory, capsys, owned, layout):
    work, _, _ = review
    root = settings(work, "codex", "report", monkeypatch)
    if layout == "beside":
        product = root.parent / "product-root"
        run_git(root.parent, "init", "-q", str(product))
        cfg = root / "sw-factory.yaml"
        cfg.write_text(cfg.read_text() + "layout: beside\nproduct_root: ../product-root\n")
    external = tmp_path_factory.mktemp("external")
    prompt = external / "brief.md"
    prompt.write_text("Independent brief")
    meta = external / "lead.json"
    monkeypatch.setenv("SW_FACTORY_LEAD_METADATA", str(meta))

    def report(label):
        meta.write_text(json.dumps(dict(thread_id="supervisor", model=label, reasoningEffort="low",
                                        observed_at="2026-12-12T12:00:00Z", transcript="discard-me")))

    report("acquisition")
    if owned:
        cfg = root / "sw-factory.yaml"
        cfg.write_text(cfg.read_text().replace("orchestration:\n", "orchestration:\n  ownership: true\n"))
        run_git(root, "init", "-q")
        assert cli.main(["session", "acquire", "FEA-9", "--host", "codex", "--session", "supervisor",
                         "--project", str(root)]) == 0
        acquired = json.loads(capsys.readouterr().out)
        assert acquired["owner"]["evidence"]["observation"]["model"] == "acquisition"
        identify(monkeypatch, acquired["run"], "supervisor")

    report("at-start")

    def fake(inv, role, text, stage, **kwargs):
        report("at-finish")
        stage.write_text("VERDICT: PASS")
        return SimpleNamespace(ok=True, out_path=stage, observation=None)

    monkeypatch.setattr(cli, "run_invocation", fake)
    output = work / "reviews/T1-r1-correctness.md"
    assert cli.main(["role", "run", "lens-correctness", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
                     "--host", "openai", "--author", "openai", "--project", str(root), "--out", str(output),
                     "--prompt", str(prompt)]) == 0
    log = capsys.readouterr().err
    assert "at-start" in log and "at-finish" in log and "discard-me" not in log
    if owned:
        assert cli.main(["session", "status", "FEA-9", "--project", str(root)]) == 0
        owner = json.loads(capsys.readouterr().out)["owner"]
        assert owner["evidence"]["observation"]["model"] == "acquisition"
    record = json.loads((work / "assignments/T1/r1/lens-correctness--primary/attempt-1.json").read_bytes())
    for stage in ("start", "finish"):
        entry = record[f"lead_{stage}"]
        assert entry["status"] == "unknown" and entry["observed"]["model"] is None
        assert entry["observation"]["model"] == f"at-{stage}"
        assert entry["requested"]["model"] != entry["observation"]["model"]
        assert "model" in entry["discrepancies"] and "discard-me" not in json.dumps(entry)


@pytest.mark.parametrize("reviewer", ["primary", "second"])
@pytest.mark.parametrize("source", ["product", "records"])
def test_peer_brief_must_be_external(review, monkeypatch, reviewer, source):
    work, _, _ = review
    records = work.parents[2]
    cfg = records / "sw-factory.yaml"
    cfg.write_text(cfg.read_text() + "layout: beside\nproduct_root: ..\n")
    prompt = (records.parent if source == "product" else records) / "unsafe.md"
    prompt.write_text("internal")
    out = work / ("reviews/T1-r1-correctness.md" if reviewer == "primary" else "reviews/T1-r1-correctness--second.md")
    monkeypatch.setattr(cli, "run_invocation", lambda *a, **k: pytest.fail("internal brief reached provider"))
    assert cli.main(["role", "run", "lens-correctness", "--host", "openai", "--author", "openai",
                     "--item", "FEA-9", "--artifact", "T1", "--round", "1", "--reviewer", reviewer,
                     "--prompt", str(prompt), "--out", str(out), "--project", str(records)]) == 1
    assert not (work / "assignments").exists()


def test_native_hint_never_reserves_a_command_attempt(review, tmp_path_factory, monkeypatch):
    work, _, _ = review
    root = settings(work, "claude", "report", monkeypatch)
    prompt = tmp_path_factory.mktemp("isolated") / "brief.md"
    prompt.write_text("independent brief")
    out = work / "reviews/T1-r1-correctness.md"
    monkeypatch.setattr(cli, "run_invocation", lambda *a, **k: pytest.fail("unexpected provider call"))
    assert cli.main(["role", "run", "lens-correctness", "--host", "claude", "--item", "FEA-9",
                     "--author", "openai", "--artifact", "T1", "--round", "1", "--prompt", str(prompt),
                     "--out", str(out), "--project", str(root)]) == 3
    assert not list((work / "assignments/T1").rglob("attempt-*.json"))
    assert not (work / "assignments/T1/reports").exists()


def test_unknown_native_provider_does_not_match_another_host(review, monkeypatch):
    work, _, _ = review
    root = settings(work, "codex", "off", monkeypatch)
    assert cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
                     "--host", "openai", "--author", "openai", "--project", str(root)]) == 0
    assert cli.main(["role", "evidence", "FEA-9", "--assignment", "T1:r1:lens-correctness:primary",
                     "--phase", "start", "--session", "helper", "--project", str(root)]) == 1
    assert not (work / "assignments/T1/reports").exists()


def test_relay_cannot_verify_or_authorize_wrong_lead(records, project, monkeypatch, tmp_path, capsys):
    meta = tmp_path / "lead.json"
    meta.write_text(json.dumps(dict(thread_id="wrong", model="model", reasoningEffort="high",
                                    observed_at="2026-12-12T12:00:00Z")))
    monkeypatch.setenv("SW_FACTORY_LEAD_METADATA", str(meta))
    cfg = records / "sw-factory.yaml"
    cfg.write_text(cfg.read_text() + "  verification: report\n")
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "lead") == 1
    assert "matching session" in capsys.readouterr().err
    cfg.write_text(cfg.read_text().replace("verification: report", "verification: required"))
    meta.write_text(meta.read_text().replace("wrong", "lead"))
    assert _call_cli(records, "acquire", "--host", "codex", "--session", "lead") == 1
    assert _call_cli(records, "status") == 0
    assert json.loads(capsys.readouterr().out)["owner"] is None
