"""Execution evidence uses field shapes only. No provider transcripts or live calls."""
from __future__ import annotations

import json

import pytest

from swfactory import evidence as ev
from swfactory.adapters import plan_invocation, run_invocation
from swfactory.assignments import freeze
from swfactory.roles import resolve_role


def test_requested_model_does_not_prove_effort():
    requested = {"model": "test-model", "effort": "high"}
    result = {"type": "result", "subtype": "success", "session_id": "session-1",
              "modelUsage": {"test-model": {}}, "result": "answer", "is_error": False}
    sample = ev.command_observation("claude", json.dumps(result))
    report = ev.evaluate("report", requested, sample)
    assert report["observed"] == {"model": "test-model", "effort": None}
    assert report["status"] == "unknown" and report["allowed"]
    assert not ev.evaluate("required", requested, sample)["allowed"]

@pytest.mark.parametrize("mode", ["off", "report", "required"])
@pytest.mark.parametrize("model,effort,status", [
    ("full-id", "high", "match"), ("alias", None, "mismatch"), (None, "HIGH", "mismatch"),
    ("full-id", None, "unknown"), (None, "high", "unknown"), (None, None, "unknown"),
])
def test_comparison(mode, model, effort, status):
    # Synthetic direct observation lives in this unit test alone.
    sample = ev.Observation("direct", "session", model, effort)
    outcome = ev.evaluate(mode, dict(model="full-id", effort="high"), sample)
    assert outcome["status"] == ("off" if mode == "off" else status)
    assert outcome["allowed"] == (mode == "off" or status == "match" or mode == "report" and status == "unknown")


@pytest.mark.parametrize("result", [
    {}, {"session_id": "s"}, {"modelUsage": {"model-name": {}}},
    {"session_id": "s", "modelUsage": {"one": {}, "two": {}}},
    {"session_id": "s", "modelUsage": ["invalid"]},
    {"session_id": "s", "modelUsage": {"one": {}}, "is_error": True},
])
def test_non_decisive_claude_shapes(result):
    payload = {"type": "result", "subtype": "success", "is_error": False, "result": "text", **result}
    sample = ev.command_observation("claude", json.dumps(payload))
    assert not sample.model and not sample.effort


def test_exec_reports_only_the_matching_thread():
    payload = '\n'.join(json.dumps(event) for event in [
        {"type": "thread.started", "thread_id": "thread"},
        {"type": "turn.completed", "usage": {"input_tokens": 99}},
    ])
    sample = ev.command_observation("openai", payload)
    assert sample.session == "thread" and sample.model is None and sample.effort is None
    assert not ev.command_observation("openai", "model: named").model
    other = payload.replace('"thread"', '"other"')
    assert ev.command_observation("openai", payload + "\n" + other).conflict


def test_claims_stay_unverified_even_if_direct_flag_is_supplied(monkeypatch):
    monkeypatch.setenv("SW_FACTORY_SIMULATED_EVIDENCE", "1")
    request = {"model": "m", "effort": "high"}
    claim = dict(thread_id="s", model="m", reasoningEffort="high", observed_at="2026-12-12T16:00:00Z",
                 direct=True, source="direct", transcript="private")
    sample = ev.host_observation("s", claim)
    assert ev.evaluate("required", request, sample)["status"] == "unknown"
    assert not ev.evaluate("required", request, sample)["allowed"]
    assert ev.evaluate("report", request, sample)["allowed"]
    assert "private" not in repr(sample)
    changed = ev.host_observation("s", {**claim, "model": "alias"})
    decision = ev.evaluate("report", request, sample, changed)
    assert decision["status"] == "unknown" and decision["discrepancies"] == ["model"]
    with pytest.raises(ValueError, match="session"):
        ev.host_observation("unrelated", claim)


def test_conflict_overrides_a_matching_sample():
    a = ev.Observation("direct", "s", "x", "high")
    b = ev.Observation("direct", "s", "x", "low")
    assert ev.evaluate("report", {"model": "x", "effort": "high"}, a, b)["status"] == "mismatch"


@pytest.mark.parametrize("host", ["openai", "claude"])
@pytest.mark.parametrize("command", [True, False])
def test_strict_preview_and_lead_refuse_before_dispatch(cfg, host, command):
    cfg.orchestration = {"verification": "required"}
    preview = ev.preview("required", host, command=command)
    assert not preview["evidence_ready"] and "effort" in preview["gaps"]
    assert ("model" not in preview["gaps"]) == (host == "claude" and command)
    with pytest.raises(ValueError, match="effort"):
        ev.check_lead(cfg, host, "s")
    cfg.orchestration = {"verification": "report"}
    assert ev.check_lead(cfg, host, "s")["status"] == "unknown"
    cfg.orchestration = None
    assert ev.check_lead(cfg, host, "s")["status"] == "off"


ROLE = "lens-security"


@pytest.fixture
def assignment(tmp_path, cfg):
    cfg.orchestration = {"verification": "report"}
    row = freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, [ROLE])
    path = tmp_path / "reviews" / "T1-r1-security.md"
    path.parent.mkdir()
    return row, path


def context(assignment, token="unique", **changes):
    row, path = assignment
    kwargs = dict(session="runner", run="run1", grant={"lead": "owner"})
    return ev.context(row, ROLE, "primary", token, path, **{**kwargs, **changes})


@pytest.mark.parametrize("changed", [
    "session", "run", "grant", "assignment", "artifact", "identity", "revision", "round", "reviewer",
    "attempt", "provider", "model", "effort", "fallback", "verification", "output", "token", "role",
])
def test_late_evidence(tmp_path, assignment, changed):
    ctx = context(assignment)
    started = ev.start(tmp_path, ctx)
    if changed == "attempt":
        replacement = ev.start(tmp_path, context(assignment, token="retry"))
        assert replacement["attempt"] == started["attempt"] + 1
        changed_ctx = ctx
    elif changed == "fallback":
        changed_ctx = context(assignment, fallback=True)
    elif changed == "output":
        changed_ctx = {**ctx, "output": str(assignment[1].with_name("elsewhere.md").resolve())}
    else:
        assert changed in ctx
        changed_ctx = {**ctx, changed: 2 if changed == "round" else "changed"}
    with pytest.raises(ValueError):
        ev.finish(tmp_path, changed_ctx, output=b"PASS")
    assert not assignment[1].exists()
    assignment[1].write_bytes(b"PASS")
    assert not ev.accepted(tmp_path, assignment[0], ROLE, "primary", "unique", assignment[1])


def test_matching_attempt_and_recheck(tmp_path, assignment):
    row, path = assignment
    ctx = context(assignment)
    started = ev.start(tmp_path, ctx)
    assert started["attempt"] == 1 and not started["allowed"]
    with pytest.raises(ValueError):
        ev.start(tmp_path, ctx)
    output = b"PASS"
    record = ev.finish(tmp_path, ctx, output=output)
    assert record["allowed"] and record["status"] == "unknown"
    with pytest.raises(ValueError):
        ev.finish(tmp_path, ctx, output=output)
    path.write_bytes(output)
    assert ev.accepted(tmp_path, row, ROLE, "primary", "unique", path)
    path.write_bytes(b"altered")
    assert not ev.accepted(tmp_path, row, ROLE, "primary", "unique", path)
    path.write_bytes(output)
    next_ctx = context(assignment, token="retry", fallback=True)
    retry = ev.start(tmp_path, next_ctx)
    assert retry["attempt"] == 2 and retry["fallback"]
    assert retry["primary"]["model"] == ctx["model"] and retry["requested"]["model"] == next_ctx["model"]
    assert not ev.accepted(tmp_path, row, ROLE, "primary", "unique", path)
    assert not ev.finish(tmp_path, next_ctx, success=False)["allowed"]


def test_mismatch_and_private_fields(tmp_path, assignment):
    ctx = context(assignment)
    ev.start(tmp_path, ctx)
    sample = ev.command_observation("claude", json.dumps(dict(
        type="result", subtype="success", session_id="s", modelUsage={"alias": {}},
        is_error=False, result="private-text", transcript="private-text")))
    record = ev.finish(tmp_path, ctx, observation=sample, output=b"private-text")
    assert record["status"] == "mismatch" and not record["allowed"]
    path = tmp_path / "assignments" / "T1" / "r1" / (ROLE + "--primary") / "attempt-1.json"
    assert "private-text" not in path.read_text()
    assert json.loads(path.read_text()) == record


def test_strict_start_precedes_all_side_effects(tmp_path, cfg):
    cfg.orchestration = {"verification": "required"}
    row = freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, [ROLE])
    with pytest.raises(ValueError, match="effort"):
        ev.start(tmp_path, context((row, tmp_path / "out")))
    assert not list(tmp_path.rglob("attempt-*.json"))


@pytest.mark.parametrize("mode", ["missing", "fail7", "sleep"])
def test_process_failure_records_no_success(tmp_path, table, fake_cli, mode, assignment, monkeypatch):
    ctx = context(assignment)
    ev.start(tmp_path, ctx)
    r = resolve_role(table, ROLE, "openai", "openai")
    out = tmp_path / "stage"
    inv = plan_invocation(r, "openai", out)
    if mode == "missing":
        monkeypatch.setenv("PATH", "")
    else:
        fake_cli.mode(mode)
    result = run_invocation(inv, r, "prompt", out, timeout_s=1, capture_evidence=True)
    assert not result.ok and not out.exists()
    record = ev.finish(tmp_path, ctx, success=result.ok, observation=result.observation)
    assert record["status"] == "failed" and not record["allowed"]


def test_no_simulation_switches(tmp_path):
    from swfactory import cli
    from swfactory.config import ConfigError, load_project_config

    with pytest.raises(SystemExit) as error:
        cli.main(["role", "preview", "--host", "claude", "--author", "openai", "--round", "1",
                  "--track", "feature", "--simulate-evidence"])
    assert error.value.code == 2
    path = tmp_path / "sw-factory.yaml"
    path.write_text("project: test\napprovers: [owner]\norchestration: {simulate_evidence: true}\n")
    with pytest.raises(ConfigError, match="simulate_evidence"):
        load_project_config(path)


def test_capture_exec_uses_json_but_never_publishes_stdout_as_a_verdict(tmp_path, table, fake_cli):
    r = resolve_role(table, ROLE, "claude", "claude")
    out = tmp_path / "stage"
    inv = plan_invocation(r, "claude", out)
    fake_cli.mode("nofile")
    result = run_invocation(inv, r, "prompt", out, capture_evidence=True)
    assert "--json" in fake_cli.calls()[0]["argv"]
    assert not result.ok and not out.exists()
    fake_cli.mode("pass")
    result = run_invocation(inv, r, "prompt", out, capture_evidence=True)
    assert result.ok and result.observation.model is None and result.observation.effort is None


def test_late_result_after_supersession(tmp_path, assignment, cfg):
    ctx = context(assignment)
    ev.start(tmp_path, ctx)
    next_ctx = context(assignment, token="replacement")
    ev.start(tmp_path, next_ctx)
    with pytest.raises(ValueError):
        ev.finish(tmp_path, ctx, output=b"stale")
    cfg.orchestration = {"verification": "report"}
    freeze(tmp_path, cfg, "T1", 2, "openai", "openai", "b" * 40, [ROLE])
    with pytest.raises(ValueError):
        ev.finish(tmp_path, next_ctx, output=b"stale")


def test_relayed_native_role_records_both_checks_and_rejects_direct_claim(tmp_path, assignment):
    ctx = context(assignment)
    metadata = dict(thread_id=ctx["session"], model=ctx["model"], reasoningEffort=ctx["effort"],
                    observed_at="2026-12-12T15:00:00Z")
    ev.start(tmp_path, ctx, metadata)
    with pytest.raises(ValueError):
        ev.finish(tmp_path, ctx, observation=ev.Observation("direct", "s", "test", "high"))
    with pytest.raises(ValueError):
        ev.finish(tmp_path, ctx, metadata={**metadata, "thread_id": "different"})
    record = ev.finish(tmp_path, ctx, metadata={**metadata, "observed_at": "2026-12-12T15:02:00Z"})
    assert record["allowed"] and record["status"] == "unknown"
    assert record["start_observation"]["source"] == record["finish_observation"]["source"] == "host-reported"
    assert record["start_observation"]["observed_at"] != record["finish_observation"]["observed_at"]


def test_binding_must_match_frozen_row_even_on_start(tmp_path, assignment):
    ctx = context(assignment)
    with pytest.raises(ValueError):
        ev.start(tmp_path, {**ctx, "model": "changed"})


def test_manual_attempt_does_not_allow_synthetic_effort(tmp_path, assignment):
    ctx = context(assignment)
    ev.start(tmp_path, ctx)
    with pytest.raises(ValueError):
        ev.finish(tmp_path, ctx, observation=ev.Observation("claude-result", "s", ctx["model"], ctx["effort"]))


def test_live_shape_fallback_credit(tmp_path, assignment):
    row, path = assignment
    ctx = context(assignment, fallback=True)
    ev.start(tmp_path, ctx)
    observation = ev.command_observation("claude", json.dumps(dict(
        type="result", subtype="success", is_error=False, session_id="attempt", modelUsage={ctx["model"]: {}})))
    path.write_bytes(b"PASS")
    saved = ev.finish(tmp_path, ctx, observation=observation, output=path.read_bytes())
    assert saved["provider"] == "claude" and saved["allowed"] and saved["fallback"]
    assert ev.accepted(tmp_path, row, ROLE, "primary", "unique", path)


def test_claude_invocation_captures_only_single_model(tmp_path, table, monkeypatch):
    from swfactory import adapters

    role = resolve_role(table, ROLE, "openai", "openai")
    assert role.vendor == "claude"
    out = tmp_path / "report"
    inv = plan_invocation(role, "openai", out)
    stdout = json.dumps(dict(type="result", subtype="success", is_error=False, session_id="attempt",
                             modelUsage={role.model: {}}, result="VERDICT: PASS"))
    monkeypatch.setattr(adapters.shutil, "which", lambda name: "claude.exe")
    monkeypatch.setattr(adapters, "_run_process", lambda *args: (0, stdout, ""))
    result = run_invocation(inv, role, "brief", out, capture_evidence=True)
    assert result.ok and result.observation.model == role.model and not result.observation.effort
    assert "modelUsage" not in out.read_text()

