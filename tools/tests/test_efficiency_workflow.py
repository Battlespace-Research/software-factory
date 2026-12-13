"""Check the lead's procedure and run examples copied from the published guide."""
import json
import re
import shlex
import shutil
from pathlib import Path

import pytest
import yaml

from swfactory import cli
from swfactory.gitutil import run_git
from swfactory.prompts import render

ROOT = Path(__file__).resolve().parents[2]


def read(name):
    return (ROOT / name).read_text(encoding="utf-8")


def test_group_requires_both_results():
    loop = read("skills/task-loop/SKILL.md")
    assert "## Review groups" in loop
    group = loop.split("## Review groups", 1)[1].split("\n## ", 1)[0]
    for rule in (
        "efficiency/<task>-r<N>-input.json", "efficiency/<task>-r<N>-plan.json",
        "private scratch", "review first", "Wait for both", "regenerate",
        "exact target commits", "progress.md", "incomplete panel", "failed tester",
        "missing coverage", "changed inputs", "stale output", "fresh review and testing",
    ):
        assert rule in group


def test_group_handoffs_preserve_authority():
    planner = read("skills/orchestrate/SKILL.md")
    assert "numbered steps" in planner and "cross-component" in planner
    assert "only the follow-ups the owner selects" in planner
    panel = read("skills/review-panel/SKILL.md")
    assert "sw-factory efficiency findings" in panel and "original verdict" in panel
    gate = read("skills/merge-gate/SKILL.md")
    assert "--reuse-full" in gate and "efficiency.environment" in gate
    assert "full-verification.json" in gate and "full-verification.md" in gate


def test_tester_can_start_before_panel_returns():
    selected = "T1.1 [api] pytest -q tests/api\nT1.2 [ui] pytest -q tests/ui"
    brief = render(ROOT / "prompts/tester-brief.md", {
        "work_id": "FEA-1", "task_id": "T1", "commits": "api: abc; ui: def",
        "verify_command": selected, "acceptance_check": "none", "demo_script": "none",
        "report_path": "tester.md",
    })
    assert "panel has passed" not in brief
    assert selected in brief
    assert "api: abc; ui: def" in brief
    assert "each target separately" in brief and "its own frozen HEAD" in brief
    for text in (brief, read("agents/tester.md")):
        assert "step IDs" in text
        assert "target directory" in text
        assert "passed task" not in text


@pytest.mark.parametrize(("command", "option"), [
    ("efficiency plan", "--input"), ("efficiency findings", "--project"), ("gate", "--reuse-full"),
])
def test_efficiency_help(command, option, capsys):
    with pytest.raises(SystemExit) as done:
        cli.main([*command.split(), "--help"])
    assert done.value.code == 0
    assert option in capsys.readouterr().out


def test_guide_commands(git_repo, monkeypatch, capsys):
    guide = read("docs/guide/reference.md").split("### Review groups\n", 1)[1].split("## Warnings", 1)[0]

    def example(language):
        return guide.split(f"```{language}\n", 1)[1].split("\n```", 1)[0]

    def command(prefix):
        line = re.search(rf"^sw-factory {prefix} .+$", guide, re.MULTILINE)
        assert line
        return shlex.split(line.group())[1:]

    monkeypatch.chdir(git_repo)
    cfg = yaml.safe_load(example("yaml"))
    assert cfg["efficiency"]["environment"]
    cfg.update(project="orders", approvers=["Alex"], verify={"quick": "all-quick", "full": "all-tests"})
    Path("sw-factory.yaml").write_text(yaml.safe_dump(cfg), encoding="utf-8")
    shutil.copyfile(ROOT / "templates/project/REVIEW.md", "REVIEW.md")
    run_git(git_repo, "add", "sw-factory.yaml", "REVIEW.md")
    run_git(git_repo, "commit", "-qm", "Set up project")
    run_git(git_repo, "switch", "-qc", "sw-factory/FEA-1-orders")
    work = Path("sw-factory/work/FEA-1-orders")
    (work / "efficiency").mkdir(parents=True)
    (work / "reviews").mkdir()
    decision = example("text")
    (work / "decisions.md").write_text(decision + "\n", encoding="utf-8")
    data = json.loads(example("json"))
    source = work / "efficiency/T1-r1-input.json"
    source.write_text(json.dumps(data), encoding="utf-8")
    for name in ("price.py", "tax.py"):
        Path(name).write_text("x = 1\n", encoding="utf-8")
    run_git(git_repo, "add", "price.py", "tax.py")
    run_git(git_repo, "commit", "-qm", "Change two parts")

    def select():
        assert cli.main(command("efficiency plan")) == 0
        return json.loads(capsys.readouterr().out)

    frozen = select()
    assert frozen["level"] == "standard" and frozen["schedule"] == "serial"
    assert not frozen["gaps"]
    assert [row["command"] for row in frozen["checks"]] == ["pytest test_price.py", "pytest test_tax.py"]
    (work / "efficiency/T1-r1-plan.json").write_text(json.dumps(frozen), encoding="utf-8")
    assert select() == frozen
    source.write_text(json.dumps(dict(data, parallel=True)), encoding="utf-8")
    parallel = select()
    assert parallel["schedule"] == "parallel" and parallel["checks"] == frozen["checks"]
    Path("other.py").write_text("pass\n", encoding="utf-8")
    changed = select()
    assert changed["gaps"] and "all-quick" in [row["command"] for row in changed["checks"]]

    for lens in ("correctness", "maintainability"):
        (work / f"reviews/T1-r1-{lens}.md").write_text(
            "VERDICT: PASS\n## Findings\n| ID | Severity | Location | Finding | Fix |\n"
            "| R1 | minor | price.py:1 | Missing units | State units |\n", encoding="utf-8")
    assert cli.main(command("efficiency findings")) == 0
    result = json.loads(capsys.readouterr().out)
    assert len(result["reviews"]) == 2 and len(result["recommended"]) == 1
    assert cli.build_parser().parse_args(command("gate")).reuse_full
