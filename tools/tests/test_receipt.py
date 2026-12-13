"""A fresh full run must earn evidence anew. An older pass cannot survive replacement."""
import json
import shutil
from pathlib import Path

import pytest
import yaml

from swfactory import full_verification as fv
from swfactory.config import load_project_config
from swfactory.full_verification import Evidence, retire
from swfactory.gitutil import run_git
from swfactory.locate import ProjectPaths
from swfactory.targets import TargetState, write_targets
from swfactory.workitems import WorkItem


def test_retire_before_replacement(tmp_path: Path):
    active = tmp_path / "full-verification.json"
    for original in ("first", "second"):
        active.write_text(original, encoding="utf-8")
        retire(tmp_path)
        # Simulate stopping before the successor can finish.
        assert not active.exists()
    retire(tmp_path)
    assert sorted(p.read_text(encoding="utf-8") for p in tmp_path.iterdir()) == ["first", "second"]


@pytest.mark.parametrize("settings", [None, "ignored", {}, {"environment": {}}, {"environment": {"": "a"}},
                                      {"environment": {"tool": " "}}, {"environment": {"tool": 2}},
                                      {"environment": {"tool": "2"}}])
def test_labels_are_explicit_and_strict(tmp_path, settings):
    path = tmp_path / "sw-factory.yaml"
    path.write_text(yaml.safe_dump(dict(project="demo", efficiency=settings)), encoding="utf-8")
    cfg = load_project_config(path)
    assert cfg.efficiency_environment == ({"tool": "2"} if settings == {"environment": {"tool": "2"}} else None)


@pytest.fixture
def scenario(git_repo):
    work = git_repo / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    item = WorkItem("FEA-1", "feature", "demo", "Demo", None, work)
    paths = ProjectPaths(git_repo, git_repo, "in-repo")
    config = git_repo / "sw-factory.yaml"
    config.write_text("project: demo\nverify: {full: test}\nefficiency: {environment: {tool: '2'}}\n", encoding="utf-8")
    (git_repo / "REVIEW.md").write_text("review rules\n", encoding="utf-8")
    run_git(git_repo, "add", "sw-factory.yaml", "REVIEW.md")
    run_git(git_repo, "commit", "-qm", "test settings")
    return paths, item, load_project_config(config)


def test_stable_round_trip(scenario):
    paths, item, _ = scenario
    fresh = Evidence(*scenario)
    assert fresh.lookup() is None
    fresh.retire()
    assert fresh.publish("passing full verification\n")
    active = item.path / "full-verification.json"
    saved = active.read_bytes()
    receipt = json.loads(saved)
    assert receipt["version"] == 1 and receipt["scope"] == "full"
    assert receipt["heads"] == {".": run_git(paths.root, "rev-parse", "HEAD")}
    assert receipt["commands"] == {".": "test"}
    assert receipt["checksum"] and receipt["report_sha256"]
    (item.path / "progress.md").write_text("next attempt", encoding="utf-8")
    for _ in range(2):
        run = Evidence(*scenario)
        assert run.lookup() == "passing full verification\n"
        run.confirm_reuse()
        assert active.read_bytes() == saved
    for broken in (b"bad", b"{}", saved.replace(b'"scope":"full"', b'"scope":"part"')):
        active.write_bytes(broken)
        assert Evidence(*scenario).lookup() is None
    active.write_bytes(saved)
    (item.path / "full-verification.md").write_bytes(b"altered")
    assert Evidence(*scenario).lookup() is None


@pytest.mark.parametrize("phase", ["fresh", "reuse"])
@pytest.mark.parametrize("field", [
    "item", "project", "product", "scope", "targets", "heads", "tracked", "untracked", "commands",
    "configuration", "rules", "factory", "sources", "os", "os_version", "hostname",
    "interpreter", "interpreter_version", "environment_label", "environment_value",
])
def test_identity_drift(scenario, monkeypatch, tmp_path, field, phase):
    paths, item, cfg = scenario
    run = Evidence(*scenario)
    if phase == "reuse":
        assert run.publish("passed")
        run = Evidence(*scenario)
        assert run.lookup() == "passed"
    if field == "item":
        item.id = "FEA-2"
    elif field in ("project", "product"):
        other = shutil.copytree(paths.root, tmp_path / "other")
        object.__setattr__(paths, "records" if field == "project" else "root", other)
    elif field == "scope":
        monkeypatch.setattr(fv, "SCOPE", "partial")
    elif field == "targets":
        (item.path / "targets.yaml").write_text(
            "- {path: nested, branch: main, base: main, start: unknown}\n", encoding="utf-8")
    elif field == "heads":
        run_git(paths.root, "commit", "--allow-empty", "-qm", "new HEAD")
    elif field in ("tracked", "untracked"):
        (paths.root / ("README.md" if field == "tracked" else "new")).write_text("dirty", encoding="utf-8")
    elif field == "commands":
        cfg.verify_full = "other"
    elif field in ("configuration", "rules"):
        file = paths.records / ("sw-factory.yaml" if field == "configuration" else "REVIEW.md")
        file.write_bytes(file.read_bytes() + b"\n")
    elif field == "factory":
        monkeypatch.setattr(fv, "__version__", "new")
    elif field == "sources":
        package = tmp_path / "changed"
        package.mkdir()
        (package / "__init__.py").write_text("# new source", encoding="utf-8")
        monkeypatch.setattr(fv, "__file__", str(package / "__init__.py"))
    elif field in ("os", "os_version", "hostname"):
        attr = {"os": "system", "os_version": "version", "hostname": "node"}[field]
        monkeypatch.setattr(fv.platform, attr, lambda: "different")
    elif field in ("interpreter", "interpreter_version"):
        monkeypatch.setattr(fv.sys, "executable" if field == "interpreter" else "version", "different")
    else:
        cfg.efficiency_environment = {"different": "2"} if field == "environment_label" else {"tool": "3"}
    with pytest.raises(ValueError, match="changed"):
        if phase == "fresh":
            run.publish("passed")
        else:
            run.confirm_reuse()
    assert not (item.path / "full-verification.json").exists()


@pytest.mark.parametrize("change", ["fresh-report", "report", "replace", "retire"])
def test_evidence_changed(scenario, change, monkeypatch):
    _, item, _ = scenario
    run = Evidence(*scenario)
    report = item.path / "full-verification.md"
    active = item.path / "full-verification.json"
    if change == "fresh-report":
        write = fv._replace

        def interfere(path, data):
            write(path, data)
            if path == report:
                report.write_bytes(b"altered")

        monkeypatch.setattr(fv, "_replace", interfere)
        with pytest.raises(ValueError, match="changed"):
            run.publish("passed")
        assert not active.exists()
        return
    assert run.publish("passed")
    run = Evidence(*scenario)
    assert run.lookup() == "passed"
    if change == "report":
        report.write_bytes(b"altered")
    elif change == "replace":
        active.write_bytes(b"replacement")
    else:
        retire(item.path)
    with pytest.raises(ValueError, match="changed"):
        run.confirm_reuse()
    if change == "replace":
        assert active.read_bytes() == b"replacement"
    else:
        assert not active.exists()


def test_nested_targets_and_record_changes(git_repo, tmp_path):
    child = shutil.copytree(git_repo, tmp_path / "child").rename(git_repo / "child")
    records = git_repo / ".sw-factory"
    paths = ProjectPaths(records, git_repo, "beside")
    work = records / "sw-factory/work/FEA-1-demo"
    work.mkdir(parents=True)
    item = WorkItem("FEA-1", "feature", "demo", "Demo", None, work)
    config = records / "sw-factory.yaml"
    config.write_text("project: demo\nlayout: beside\nverify: {full: test}\n"
                      "efficiency: {environment: {tool: '2'}}\n"
                      "targets: {child: {verify: {full: custom}}}\n", encoding="utf-8")
    cfg = load_project_config(config)
    rules = records / "REVIEW.md"
    rules.write_bytes(b"rules")
    head = run_git(git_repo, "rev-parse", "HEAD")
    states = [TargetState(name, "main", "main", head) for name in (".", "child")]
    write_targets(work, states)

    def attempt():
        return Evidence(paths, item, cfg)

    assert attempt().publish("passed")
    saved = json.loads((work / "full-verification.json").read_bytes())
    assert saved["commands"] == {".": "test", "child": "custom"}
    assert saved["heads"] == {".": head, "child": head}
    original_config = config.read_text(encoding="utf-8")
    for old, new, key in (("custom", "next", "commands"), ("tool:", "sdk:", "environment"),
                          ("'2'", "'3'", "environment")):
        config.write_text(original_config.replace(old, new), encoding="utf-8")
        changed = Evidence(paths, item, load_project_config(config))
        assert changed.identity[key] != saved[key]
        assert changed.identity["configuration"] != saved["configuration"]
        assert changed.lookup() is None
    config.write_text(original_config, encoding="utf-8")
    assert attempt().lookup() == "passed"
    for path in (config, rules):
        original = path.read_bytes()
        path.write_bytes(original + b"\n")
        assert attempt().lookup() is None
        path.write_bytes(original)
    (child / "new").write_text("dirty", encoding="utf-8")
    assert attempt().lookup() is None
    assert not attempt().publish("passed")
    (child / "new").unlink()
    run_git(child, "commit", "-qm", "new head", "--allow-empty")
    assert attempt().lookup() is None
    for bad in ("not a list", "[]", "["):
        (work / "targets.yaml").write_text(bad, encoding="utf-8")
        assert not attempt().publish("passed")
    write_targets(work, states * 2)
    assert not attempt().publish("passed")
