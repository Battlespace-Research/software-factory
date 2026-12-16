"""Two independent clones coordinate through a disposable bare remote."""
import json

import pytest

from swfactory.cli import main
from swfactory.gitutil import run_git


@pytest.fixture
def clones(git_repo, tmp_path, monkeypatch):
    for key in ("SW_FACTORY_SESSION", "SW_FACTORY_RUN", "SW_FACTORY_HOST"):
        monkeypatch.delenv(key, raising=False)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    other = tmp_path / "other"
    run_git(tmp_path, "clone", "-q", str(tmp_path / "origin.git"), str(other))
    run_git(other, "config", "user.name", "Other Test")
    run_git(other, "config", "user.email", "other@example.invalid")
    for repo in (git_repo, other):
        (repo / "sw-factory.yaml").write_text("project: Test\ncoordination: {remote: origin}\n", encoding="utf-8")
    return git_repo, other


@pytest.fixture
def cli(capsys):
    def invoke(repo, *args, refused=False):
        code = main([*args, "--project", str(repo)])
        output = capsys.readouterr()
        if refused:
            assert code and output.err and not output.out, output
            return
        assert code == 0, output.err
        return json.loads(output.out) if output.out else None

    return invoke


def test_custom_launcher_coordinates_items_and_resources_across_clones(clones, cli, monkeypatch):
    desk, laptop = clones
    run_git(laptop, "switch", "-qc", "other-work")
    cli(desk, "coordination", "init")
    assert cli(laptop, "coordination", "status")["claims"] == {}
    first = cli(desk, "coordination", "acquire", "FEA-1", "--machine", "desk", "--resource", "linux-1")
    public = cli(laptop, "coordination", "status")
    claim = public["claims"]["FEA-1"]
    assert claim["id"] == first["claim"]["id"]
    assert claim["machine"] == "desk" and claim["branch"] == "main"
    assert "linux-1" in claim["resources"]
    assert first["run"] and first["run"] not in json.dumps(public)

    cli(laptop, "coordination", "acquire", "FEA-1", "--machine", "laptop", refused=True)
    cli(laptop, "coordination", "acquire", "FEA-2", "--machine", "laptop", "--resource", "linux-1", refused=True)
    second = cli(laptop, "coordination", "acquire", "FEA-2", "--machine", "laptop", "--resource", "linux-2")
    monkeypatch.setenv("SW_FACTORY_RUN", second["run"])
    cli(desk, "coordination", "check", "FEA-1", refused=True)
    cli(desk, "coordination", "release", "FEA-1", refused=True)
    monkeypatch.setenv("SW_FACTORY_RUN", first["run"])
    cli(desk, "coordination", "check", "FEA-1")
    cli(desk, "coordination", "release", "FEA-1")
    assert set(cli(laptop, "coordination", "status")["claims"]) == {"FEA-2"}
    monkeypatch.setenv("SW_FACTORY_RUN", second["run"])
    cli(laptop, "coordination", "release", "FEA-2")
    assert cli(desk, "coordination", "status")["claims"] == {}


def test_recovery_targets_one_confirmed_drained_claim(clones, cli, monkeypatch):
    desk, laptop = clones
    cli(desk, "coordination", "init")
    old = cli(desk, "coordination", "acquire", "FEA-1", "--machine", "desk")
    recover = ("coordination", "recover", "FEA-1", "--expected-claim", old["claim"]["id"])
    cli(laptop, *recover, "--owner-confirmed", refused=True)
    cli(laptop, *recover, "--drained", refused=True)
    cli(laptop, *recover, "--owner-confirmed", "--drained")
    new = cli(laptop, "coordination", "acquire", "FEA-1", "--machine", "laptop")
    assert new["claim"]["id"] != old["claim"]["id"]
    cli(desk, *recover, "--owner-confirmed", "--drained", refused=True)
    monkeypatch.setenv("SW_FACTORY_RUN", old["run"])
    cli(desk, "coordination", "check", "FEA-1", refused=True)
    cli(desk, "coordination", "release", "FEA-1", refused=True)
    assert cli(desk, "coordination", "status")["claims"]["FEA-1"]["id"] == new["claim"]["id"]


@pytest.fixture
def sessions(clones, cli):
    for repo in clones:
        with (repo / "sw-factory.yaml").open("a", encoding="utf-8") as config:
            config.write("orchestration: {ownership: true}\n")
        work = repo / "sw-factory/work/FEA-1-session"
        work.mkdir(parents=True)
        (work / "progress.md").write_text("pending test\n", encoding="utf-8")
    cli(clones[0], "coordination", "init")
    return clones


def test_session_claim_and_release_are_visible_to_another_clone(sessions, cli, monkeypatch):
    desk, laptop = sessions
    acquire = ("session", "acquire", "FEA-1", "--host", "codex", "--session", "lead", "--machine")
    lead = cli(desk, *acquire, "desk", "--resource", "linux-1")
    public = cli(laptop, "coordination", "status")
    assert lead["run"] not in json.dumps(public)
    claim = public["claims"]["FEA-1"]
    assert claim["machine"] == "desk" and "linux-1" in claim["resources"]
    cli(laptop, *acquire, "laptop", refused=True)
    assert cli(laptop, "session", "status", "FEA-1")["owner"] is None
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_RUN", lead["run"])
    assert cli(desk, "session", "check", "FEA-1")["identity"] == "lead"
    cli(desk, "session", "release", "FEA-1", "--note", "resume tests")
    assert cli(laptop, "coordination", "status")["claims"] == {}


def test_session_check_revalidates_remote_after_recovery(sessions, cli, monkeypatch):
    desk, laptop = sessions
    acquire = ("session", "acquire", "FEA-1", "--host", "codex", "--session", "lead", "--machine")
    old = cli(desk, *acquire, "desk")
    claim = cli(laptop, "coordination", "status")["claims"]["FEA-1"]
    cli(laptop, "coordination", "recover", "FEA-1", "--expected-claim", claim["id"], "--owner-confirmed", "--drained")
    cli(laptop, *acquire, "laptop")
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_RUN", old["run"])
    cli(desk, "session", "check", "FEA-1", refused=True)
    assert cli(desk, "coordination", "status")["claims"]["FEA-1"]["machine"] == "laptop"


def test_work_new_uses_registry_and_progress_requires_current_claim(clones, cli, monkeypatch):
    a, b = clones
    new = ("work", "new", "--track", "feature", "--slug", "park", "--title", "Park")
    cli(a, *new, refused=True)
    assert not (a / "sw-factory/work").exists()
    cli(a, "coordination", "init")
    cli(b, "coordination", "init", refused=True)
    first = cli(a, *new)
    assert first["id"] == "FEA-1"
    assert cli(b, *new)["id"] == "FEA-2"
    claim = cli(a, "coordination", "acquire", first["id"], "--machine", "desk")
    change = ("work", "set-status", first["id"], "--stage", "build", "--state", "active",
              "--next", "review", "--note", "draft")
    cli(a, *change, refused=True)
    monkeypatch.setenv("SW_FACTORY_RUN", claim["run"])
    cli(a, *change)
    progress = a / first["folder"] / "progress.md"
    saved = progress.read_bytes()
    cli(b, "coordination", "recover", first["id"], "--expected-claim", claim["claim"]["id"],
        "--owner-confirmed", "--drained")
    cli(a, *change, refused=True)
    assert progress.read_bytes() == saved


@pytest.mark.parametrize("value", ["null", "false", "{}", "{remote: ''}", "{remote: -x}",
                                   "{remote: https://example.invalid/host}", "{remote: origin, ttl: 1}"])
def test_configuration_fails_closed(tmp_path, value):
    from swfactory.config import ConfigError, load_project_config

    cfg = tmp_path / "sw-factory.yaml"
    cfg.write_text(f"project: Test\ncoordination: {value}\n")
    with pytest.raises(ConfigError, match="coordination"):
        load_project_config(cfg)


def test_local_recovery_after_remote_takeover_does_not_remove_replacement(sessions, cli, monkeypatch):
    desk, laptop = sessions
    acquire = ("session", "acquire", "FEA-1", "--host", "codex", "--session", "lead", "--machine")
    old = cli(desk, *acquire, "desk")
    cli(laptop, "coordination", "recover", "FEA-1", "--expected-claim", old["owner"]["claim"]["id"],
        "--owner-confirmed", "--drained")
    new = cli(laptop, *acquire, "laptop")
    cli(desk, "session", "recover", "FEA-1", "--expected-run", old["run"], "--owner-confirmed",
        "--drained", "--note", "previous owner stopped")
    assert cli(desk, "coordination", "status")["claims"]["FEA-1"] == new["owner"]["claim"]
    assert cli(desk, "session", "status", "FEA-1")["owner"] is None


def test_initialization_reads_unfetched_remote_work_and_honors_single_branch(clones, cli, monkeypatch):
    a, b = clones
    run_git(b, "push", "-q", "origin", "HEAD:refs/heads/sw-factory/FEA-22b-existing")
    work = b / "sw-factory/work/EPIC-12-survey"
    work.mkdir(parents=True)
    (work / "progress.md").write_text("existing")
    run_git(b, "add", "sw-factory")
    run_git(b, "commit", "-qm", "other machine progress")
    run_git(b, "push", "-q", "origin", "HEAD:refs/heads/shared")
    for repo in clones:
        with (repo / "sw-factory.yaml").open("a") as file:
            file.write("branching: single\nwork_branch: shared\nbranch_prefix: custom/\n")
    assert cli(a, "coordination", "init")["numbers"] == {"FEA": 22, "EPIC": 12, "FIX": 0}
    run_git(b, "tag", "main")
    first = cli(a, "coordination", "acquire", "FEA-3", "--machine", "a")
    cli(b, "coordination", "acquire", "FIX-2", "--machine", "b", refused=True)
    new = ("work", "new", "--track", "feature", "--slug", "other", "--title", "Other")
    cli(b, *new, refused=True)
    monkeypatch.setenv("SW_FACTORY_RUN", first["run"])
    cli(a, "coordination", "release", "FEA-3")
    cli(b, *new, refused=True)  # stale intake run
    monkeypatch.delenv("SW_FACTORY_RUN")
    assert cli(b, *new)["id"] == "FEA-23"
    assert cli(a, "coordination", "status")["claims"] == {}


def test_beside_claim_tracks_target_branch_across_start_and_finish(clones, cli, monkeypatch):
    records, product = clones
    (records / "sw-factory.yaml").write_text(
        "project: Demo\nlayout: beside\nproduct_root: ../other\ncoordination: {remote: origin}\n")
    (product / "sw-factory.yaml").unlink()
    cli(records, "coordination", "init")
    item = cli(records, "work", "new", "--track", "feature", "--slug", "move", "--title", "Move")
    owner = cli(records, "coordination", "acquire", item["id"], "--machine", "desktop")
    assert owner["claim"]["branch"] == "sw-factory/FEA-1-move"
    monkeypatch.setenv("SW_FACTORY_RUN", owner["run"])
    cli(records, "target", "start", item["id"], ".")
    cli(records, "coordination", "check", item["id"])
    cli(records, "target", "finish", item["id"], ".")
    cli(records, "coordination", "release", item["id"])
    assert cli(records, "coordination", "status")["claims"] == {}


def test_unrelated_registry_branch_is_preserved(clones, cli):
    desk, laptop = clones
    ref = "refs/heads/sw-factory-coordination"
    run_git(desk, "push", "origin", f"HEAD:{ref}")
    original = run_git(desk, "ls-remote", "origin", ref)
    cli(laptop, "coordination", "init", refused=True)
    cli(laptop, "coordination", "status", refused=True)
    cli(laptop, "coordination", "acquire", "FEA-1", "--machine", "laptop", refused=True)
    assert run_git(desk, "ls-remote", "origin", ref) == original


def test_branch_change_and_mismatched_push_url_stop_work(clones, cli, monkeypatch):
    desk, laptop = clones
    cli(desk, "coordination", "init")
    claim = cli(desk, "coordination", "acquire", "FEA-1", "--machine", "desk")
    monkeypatch.setenv("SW_FACTORY_RUN", claim["run"])
    run_git(desk, "switch", "-qc", "unrelated")
    cli(desk, "coordination", "check", "FEA-1", refused=True)
    run_git(desk, "remote", "set-url", "--push", "origin", str(laptop))
    cli(desk, "coordination", "release", "FEA-1", refused=True)
    assert "FEA-1" in cli(laptop, "coordination", "status")["claims"]


def test_recovered_job_cannot_publish(sessions, cli, monkeypatch):
    from swfactory.coordination import Registry
    from swfactory.sessions import Refused, Session

    desk, laptop = sessions
    lead = cli(desk, "session", "acquire", "FEA-1", "--host", "codex", "--session", "lead", "--machine", "desk")
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_RUN", lead["run"])
    session = Session(desk, "FEA-1", registry=Registry(desk, "origin"))
    with session.job("review", lambda key: {"output": str(desk / "report")}) as job:
        cli(laptop, "coordination", "recover", "FEA-1", "--expected-claim", lead["owner"]["claim"]["id"],
            "--owner-confirmed", "--drained")
        with pytest.raises(Refused, match="stale shared claim"):
            with job.publish():
                pytest.fail("a stale job published output")


def test_custom_launcher_group_and_intake_are_atomic(clones, cli, monkeypatch):
    desk, laptop = clones
    for repo in clones:
        with (repo / "sw-factory.yaml").open("a") as file:
            file.write("branching: single\nwork_branch: main\n")
    run_git(laptop, "switch", "-qc", "independent")
    cli(desk, "coordination", "init")
    group = cli(desk, "coordination", "acquire", "intake", "--also", "FIX-9", "--machine", "desk")
    monkeypatch.setenv("SW_FACTORY_RUN", group["run"])
    cli(desk, "coordination", "check", "FIX-9")
    cli(laptop, "coordination", "acquire", "EPIC-3", "--also", "FIX-9", "--machine", "laptop", refused=True)
    assert cli(laptop, "coordination", "status")["numbers"]["EPIC"] == 0
    new = cli(desk, "work", "new", "--track", "feature", "--slug", "sample", "--title", "Example")
    cli(desk, "coordination", "check", new["id"])
    cli(laptop, "coordination", "acquire", new["id"], "--machine", "laptop", refused=True)
    cli(desk, "coordination", "release", "FIX-9", refused=True)
    cli(desk, "coordination", "release", "intake")
    assert cli(laptop, "coordination", "status")["claims"] == {}
