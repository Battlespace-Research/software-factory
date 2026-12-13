"""End-to-end factory workflows in disposable repositories. Only provider replies are simulated."""
import hashlib
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from swfactory import cli, evidence
from swfactory.assignments import digest, latest
from swfactory.gitutil import run_git
from swfactory.targets import read_targets
from test_sessions import _commit, identify
from test_mergegate import head
from test_owner_exception import commit_records


def assert_captures(work: Path) -> None:
    records = work.parents[2]
    commits = {r.path: head(records.parent / "products" / r.path) for r in read_targets(work)}
    expected = ["gate-m2-full-1", "gate-full-1"]
    assert {p.stem for p in (work / "checks").glob("*.json")} == set(expected)
    assert commits
    for n, stem in enumerate(expected, 1):
        record = json.loads((work / f"checks/{stem}.json").read_bytes())
        assert record.pop("digest") == digest(record)
        assert record["commits"] == commits and record["exit_code"] == 7
        assert record["task"] == stem.removesuffix("-full-1")
        assert record["attempt"] == 1 and record["kind"] == "full" and record["item"] == "EPIC-1"
        log = work / f"reviews/{stem}.log"
        data = log.read_bytes()
        assert record["result"] == {"path": log.relative_to(records).as_posix(),
                                    "sha256": hashlib.sha256(data).hexdigest()}
        assert data.decode().strip() == f"FAILED run_{n}"
        assert record["failed"] == [f"run_{n}"]


def test_capture_control(tmp_path):
    work = tmp_path / "sw-factory/work/EPIC-1-demo"
    checks = work / "checks"
    checks.mkdir(parents=True)
    for name in ("gate-full-1", "gate-full-2"):
        (checks / f"{name}.json").write_text("{}")
    with pytest.raises(AssertionError):
        assert_captures(work)


class Project:
    """An item with its own branch and optional child targets in an isolated Git fixture."""

    def __init__(self, root, monkeypatch, capsys, *, layout="single", owned=False, epic=False):
        self.root, self.mp, self.capture = root, monkeypatch, capsys
        self.item, self.task = ("EPIC-1", "M2-T1") if epic else ("FEA-1", "T1")
        self.project = ["--project", str(root)]
        self.work = root / f"sw-factory/work/{self.item}-demo"
        self.work.mkdir(parents=True)
        self.report = self.work / "merge-gate.md"
        self.assignment = f"{self.task}:r1:lens-correctness:primary"
        self.settings = root / "sw-factory.yaml"
        self.marker = root.parent / "invocations"
        self.marker.write_text("")
        script = root.parent / "verify.py"
        script.write_text("""from pathlib import Path
marker = Path(__file__).with_name("invocations")
number = len(marker.read_text().splitlines()) + 1
with marker.open("a") as stream:
    print(number, file=stream)
""" + ('print(f"FAILED run_{number}")\nraise SystemExit(7)\n' if epic else 'print("ok")\n'))
        command = f'"{sys.executable}" "{script}"'
        beside = layout == "beside"
        self.product = root.parent / "products" if beside else root
        self.product.mkdir(exist_ok=True)
        layout_text = "layout: beside\nproduct_root: ../products\n" if beside else ""
        failure = "  failure_review: lens-correctness\n" if epic else ""
        self.settings.write_text(
            f"project: Demo\n{layout_text}approvers: [Alice]\nverify:\n  quick: q\n  full: {json.dumps(command)}\n"
            f"orchestration:\n  ownership: {str(owned).lower()}\n  verification: report\n{failure}")
        (root / "REVIEW.md").write_text(
            "---\nlenses: [correctness]\ntracks:\n  feature: [correctness]\n  epic: [correctness]\n"
            "---\n## Lens: correctness\n- Check the observed result.\n")
        run_git(root, "switch", "-qc", f"sw-factory/{self.work.name}")
        (self.work / "progress.md").write_text("Status: build\n")
        if layout != "single":
            self.targets(self.work, ["one", "two"])
        commit_records(root)
        monkeypatch.setenv("SW_FACTORY_HOST", "codex")
        monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
        monkeypatch.delenv("SW_FACTORY_RUN", raising=False)
        if owned:
            self.run = self.acquire("lead")
        prompt = root.parent / "prompt.md"
        prompt.write_text("Check this change")
        self.output = self.work / f"reviews/{self.task}-r1-correctness.md"

        def provider(inv, resolved, text, stage, **kwargs):
            stage.write_text("VERDICT: PASS")
            return SimpleNamespace(ok=True, observation=None, out_path=stage)

        monkeypatch.setattr(cli, "run_invocation", provider)
        assert cli.main(["role", "run", "lens-correctness", "--host", "openai", "--author", "claude",
                         "--item", self.item, "--artifact", self.task, "--round", "1",
                         "--prompt", str(prompt), "--out", str(self.output), *self.project]) == 0
        assert cli.main(["panel", "combine", str(self.work), "--task", self.task, "--round", "1"]) == 0
        commit_records(root)

    def targets(self, work, names):
        rows = []
        for name in names:
            repo = self.product / name
            run_git(self.product, "init", "-q", "-b", "main", name)
            (repo / "source").write_text("initial")
            _commit(repo)
            branch = "sw-factory/" + work.name
            rows.append(dict(path=name, base="main", branch=branch, start=head(repo)))
            run_git(repo, "switch", "-qc", branch)
            (repo / "source").write_text("reviewed")
            _commit(repo)
        (work / "targets.yaml").write_text(json.dumps(rows))

    def session(self, action, *args, item=None):
        return cli.main(["session", action, item or self.item, *args, *self.project])

    def acquire(self, name, item=None):
        self.capture.readouterr()
        assert self.session("acquire", "--host", "codex", "--session", name, item=item) == 0
        run = json.loads(self.capture.readouterr().out)["run"]
        identify(self.mp, run, name)
        return run

    def gate(self, *args):
        return cli.main(["gate", self.item, "--spot-check", "verified fixture", *args, *self.project])

    def heads(self):
        return {r.path: head(self.product / r.path) for r in read_targets(self.work)} or {".": head(self.root)}


def test_milestone_capture(git_repo, monkeypatch, capsys):
    project = Project(git_repo, monkeypatch, capsys, layout="beside", epic=True)
    work = project.work
    tested = project.heads()
    milestone = ["--milestone", "2"]
    for options in [milestone, []]:
        assert project.gate(*options) == 1
        report = project.report.read_text(encoding="utf-8")
        assert report.startswith("GATE: FAIL") and "- verify-full: FAIL" in report
        assert project.heads() == tested
        commit_records(git_repo)
    assert_captures(work)
    # Even a consistent log digest must not let the other run or an old commit pass.
    path = work / "checks/gate-full-1.json"
    log = work / "reviews/gate-full-1.log"
    original, output = path.read_bytes(), log.read_bytes()
    for change in ("swapped", "duplicate", "old commit", "old run"):
        record = json.loads(original)
        if change == "old commit":
            record["commits"]["one"] = read_targets(work)[0].start
        elif change == "swapped":
            record["result"] = json.loads((work / "checks/gate-m2-full-1.json").read_bytes())["result"]
        else:
            log.write_bytes(b"FAILED run_1\n" if change == "duplicate" else b"FAILED run_0\n")
            record["result"]["sha256"] = hashlib.sha256(log.read_bytes()).hexdigest()
        del record["digest"]
        record["digest"] = digest(record)
        path.write_text(json.dumps(record))
        with pytest.raises(AssertionError):
            assert_captures(work)
        path.write_bytes(original)
        log.write_bytes(output)
    for option in [["--no-verify"], ["--verified-by", "merge-gate.md", "--verified-at", head(git_repo)], []]:
        if not option:
            cfg = project.settings
            cfg.write_text(cfg.read_text().replace("  failure_review: lens-correctness\n", ""))
        capsys.readouterr()
        assert project.gate(*milestone, *option) != 0
        assert "--milestone needs a full verification run" in capsys.readouterr().err
        assert project.marker.read_text().splitlines() == ["1", "2"]
        assert_captures(work)


@pytest.mark.parametrize("layout", ["single", "in-project", "beside"])
def test_real_target_gate(git_repo, monkeypatch, capsys, layout):
    project = Project(git_repo, monkeypatch, capsys, layout=layout)
    revisions = project.heads()
    targets = project.work / "targets.yaml"
    before = targets.read_bytes() if targets.exists() else None
    expected = revisions["."] if layout == "single" else ", ".join(f"{k}@{v}" for k, v in revisions.items())
    assert project.gate() == 0
    report = project.report.read_text(encoding="utf-8")
    assert report.splitlines()[:2] == ["GATE: PASS", f"Commit: {expected}"]
    assert project.heads() == revisions
    assert (targets.read_bytes() if targets.exists() else None) == before
    assert project.marker.read_text().splitlines() == ["1"]


def test_gate_authority(git_repo, monkeypatch, capsys):
    project = Project(git_repo, monkeypatch, capsys, owned=True, layout="beside")
    project.report.write_text("previous")
    capsys.readouterr()
    assert project.session("register", "--worker", "worker", "--assignment", project.assignment) == 0
    worker = json.loads(capsys.readouterr().out)["run"]
    for actor, run in (("worker", worker), ("observer", project.run), ("lead", "stale"), (None, None)):
        if actor:
            identify(monkeypatch, run, actor)
        else:
            monkeypatch.delenv("SW_FACTORY_SESSION")
            monkeypatch.delenv("SW_FACTORY_RUN")
        assert project.gate() == 1
        assert project.marker.read_text() == "" and project.report.read_text() == "previous"
    identify(monkeypatch, project.run, "lead")
    assert project.session("unregister", "--worker", "worker") == 0
    assert project.gate() == 0 and project.marker.read_text().splitlines() == ["1"]
    assert project.report.read_text(encoding="utf-8").startswith("GATE: PASS")


def test_lead_loss_before_publication(git_repo, monkeypatch, capsys):
    project = Project(git_repo, monkeypatch, capsys)
    project.report.write_text("previous")
    verify = cli.run_gate

    def after_verification(*args, **kwargs):
        report = verify(*args, **kwargs)
        assert report.ok
        monkeypatch.delenv("SW_FACTORY_SESSION")
        return report

    monkeypatch.setattr(cli, "run_gate", after_verification)
    assert project.gate() == 1
    assert "lead evidence requires" in capsys.readouterr().err
    assert project.marker.read_text().splitlines() == ["1"] and project.report.read_text() == "previous"


@pytest.mark.parametrize("change", ["target", "item", "none"])
def test_target_handoff(git_repo, monkeypatch, capsys, change):
    project = Project(git_repo, monkeypatch, capsys, layout="beside", owned=True)
    assert project.session("release", "--note", "next task") == 0
    if change == "target":
        child = project.product / "two"
        run_git(child, "-c", "user.email=test@example.org", "-c", "user.name=Test",
                "commit", "--allow-empty", "-qm", "Advance only the target HEAD")
    elif change == "item":
        (project.work / "progress.md").write_text("Status: changed\n")
    if change != "none":
        capsys.readouterr()
        assert project.session("acquire", "--host", "codex", "--session", "next") == 1
        assert ("targets" if change == "target" else "pending") in capsys.readouterr().err
        return
    successor = project.acquire("next")
    assert successor != project.run
    identify(monkeypatch, project.run, "lead")
    assert project.session("release", "--note", "stale") == 1
    identify(monkeypatch, successor, "next")
    assert project.session("release", "--note", "completed handoff") == 0


def test_independent_items(git_repo, monkeypatch, capsys):
    project = Project(git_repo, monkeypatch, capsys, layout="beside", owned=True)
    other = project.work.parent / "FEA-2-next"
    other.mkdir()
    project.targets(other, ["three"])
    second = project.acquire("second", item="FEA-2")
    identify(monkeypatch, project.run, "lead")
    assert project.session("begin", "--assignment", project.assignment) == 0
    assert project.session("release", "--note", "wrong lead", item="FEA-2") == 1
    assert project.session("release", "--note", "busy") == 1
    identify(monkeypatch, second, "second")
    assert project.session("release", "--note", "independent", item="FEA-2") == 0
    identify(monkeypatch, project.run, "lead")
    assert project.session("end", "--assignment", project.assignment) == 0
    assert project.session("release", "--note", "done") == 0


def attempt(project):
    return project.work / "assignments/T1/r1/lens-correctness--primary/attempt-1.json"


def test_lead_attribution(git_repo, monkeypatch, capsys):
    project = Project(git_repo, monkeypatch, capsys, owned=True)
    record = json.loads(attempt(project).read_bytes())
    assert record["session"] == "lead" and record["run"] == project.run and record["grant"] is None
    assert record["allowed"] and record["output_sha256"] == hashlib.sha256(project.output.read_bytes()).hexdigest()


def test_completed_binding(git_repo, monkeypatch, capsys):
    project = Project(git_repo, monkeypatch, capsys)
    row = latest(project.work, "T1")
    path = attempt(project)
    original = path.read_bytes()
    token = json.loads(original)["token"]
    output = project.output
    answer = output.read_bytes()

    def credited():
        return evidence.accepted(project.work, row, "lens-correctness", "primary", token, output)

    assert credited()
    for field in ("token", "assignment", "role", "reviewer", "revision", "provider", "model", "effort",
                  "fallback", "output", "bytes"):
        record = json.loads(original)
        if field == "bytes":
            output.write_bytes(answer + b"!")
        elif field in ("model", "effort"):
            record["requested"][field] = "different"
        else:
            record[field] = True if field == "fallback" else "different"
        del record["digest"]
        record["digest"] = digest(record)
        path.write_text(json.dumps(record))
        assert not credited(), field
        path.write_bytes(original)
        output.write_bytes(answer)
        assert credited(), field
