"""Targets: the product repos a work item changes, branched in place. Every repo is real git under ``tmp_path``."""
from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest

from conftest import make_git_repo
from swfactory import cli
from swfactory.config import ProjectConfig, TargetConfig
from swfactory.gitutil import GitError, current_branch, run_git
from swfactory.locate import ProjectPaths
from swfactory.targets import (
    TARGETS_FILE,
    TargetState,
    check_target,
    default_base,
    finish_target,
    read_targets,
    start_target,
    target_diff,
    target_heads,
    target_settings,
    write_targets,
)
from swfactory.workitems import WorkItem

BRANCH = "sw-factory/FIX-1-radio-label"
OTHER = "sw-factory/FIX-2-other"


def commit_file(repo: Path, name: str, text: str = "x\n") -> str:
    (repo / name).write_text(text, encoding="utf-8", newline="\n")
    run_git(repo, "add", name)
    run_git(repo, "commit", "-q", "-m", f"add {name}")
    return run_git(repo, "rev-parse", "HEAD")


@pytest.fixture
def product(git_repo: Path) -> Path:
    return git_repo


@pytest.fixture
def radio(product: Path, tmp_path: Path) -> Path:
    """``product/plugins/radio``: its own repo (with its own origin) inside the product's folder."""
    source = tmp_path / "radio-src"
    source.mkdir()
    made = make_git_repo(source, "main", with_origin=True)
    (product / "plugins").mkdir()
    return Path(shutil.move(str(made), str(product / "plugins" / "radio")))


@pytest.fixture
def records_repo(tmp_path: Path, isolated_git_config: None) -> Path:
    """The records home, in its own repo next to the product (``tmp_path/records/repo``)."""
    (tmp_path / "records").mkdir()
    return make_git_repo(tmp_path / "records", "main", with_origin=False)


@pytest.fixture
def paths(product: Path, records_repo: Path) -> ProjectPaths:
    return ProjectPaths(records=records_repo, root=product, layout="beside")


@pytest.fixture
def item(records_repo: Path) -> WorkItem:
    folder = records_repo / "sw-factory" / "work" / "FIX-1-radio-label"
    folder.mkdir(parents=True)
    return WorkItem("FIX-1", "fix", "radio-label", "Radio label", None, folder)


def test_start_cuts_the_branch_from_base_in_place(paths, cfg_beside, item, radio):
    s = start_target(paths, cfg_beside, item, "plugins/radio")
    assert current_branch(radio) == BRANCH and s.base == "main"
    assert s.branch == BRANCH and s.path == "plugins/radio"
    assert s.start == run_git(radio, "rev-parse", "main")
    assert read_targets(item.path) == [s]
    assert (item.path / TARGETS_FILE).is_file()


def test_start_uses_the_branch_prefix_setting(paths, cfg_beside, item, radio):
    s = start_target(paths, dataclasses.replace(cfg_beside, branch_prefix="me/"), item, "plugins/radio")
    assert s.branch == "me/FIX-1-radio-label" and current_branch(radio) == "me/FIX-1-radio-label"


def test_start_refuses_tracked_changes(paths, cfg_beside, item, radio):
    (radio / "README.md").write_text("changed\n", encoding="utf-8")
    with pytest.raises(GitError, match="README.md"):
        start_target(paths, cfg_beside, item, "plugins/radio")
    assert current_branch(radio) == "main"
    assert run_git(radio, "branch", "--list", BRANCH) == ""
    assert read_targets(item.path) == []


def test_start_ignores_untracked_files(paths, cfg_beside, item, radio):
    (radio / "scratch.txt").write_text("x\n", encoding="utf-8")
    assert start_target(paths, cfg_beside, item, "plugins/radio").branch == BRANCH


def test_start_ignores_submodule_pointer_changes_in_the_root(paths, cfg_beside, item, product, tmp_path):
    source = tmp_path / "libsrc"
    source.mkdir()
    made = make_git_repo(source, "main", with_origin=False)
    run_git(product, "-c", "protocol.file.allow=always", "submodule", "add", made.as_posix(), "libsub")
    run_git(product, "commit", "-q", "-m", "add submodule")
    for key, value in (("user.name", "Factory Test"), ("user.email", "factory-test@example.invalid")):
        run_git(product / "libsub", "config", key, value)
    commit_file(product / "libsub", "new.txt")  # the checkout moves on: the root now shows a modified gitlink
    assert "libsub" in run_git(product, "status", "--porcelain")
    s = start_target(paths, cfg_beside, item, ".")
    assert current_branch(product) == BRANCH and s.path == "."


def test_start_allow_dirty_carries_changes(paths, cfg_beside, item, radio):
    (radio / "README.md").write_text("changed\n", encoding="utf-8")
    start_target(paths, cfg_beside, item, "plugins/radio", allow_dirty=True)
    assert current_branch(radio) == BRANCH
    assert "README.md" in run_git(radio, "status", "--porcelain")


def test_start_root_repo_target_dot(paths, cfg_beside, item, product):
    s = start_target(paths, cfg_beside, item, ".")
    assert current_branch(product) == BRANCH and read_targets(item.path) == [s]


def test_start_refuses_a_folder_that_is_not_a_repo_top(paths, cfg_beside, item, product):
    (product / "sub").mkdir()
    with pytest.raises(GitError, match="top"):
        start_target(paths, cfg_beside, item, "sub")
    assert current_branch(product) == "main"


def test_start_from_detached_head(paths, cfg_beside, item, radio):
    run_git(radio, "switch", "--detach")
    assert current_branch(radio) is None
    start_target(paths, cfg_beside, item, "plugins/radio")
    assert current_branch(radio) == BRANCH


def test_start_uses_origin_base_when_the_local_one_is_missing(paths, cfg_beside, item, radio):
    run_git(radio, "switch", "-c", "scratch")
    run_git(radio, "branch", "-D", "main")
    s = start_target(paths, cfg_beside, item, "plugins/radio")
    assert s.start == run_git(radio, "rev-parse", "origin/main")


def test_start_existing_branch_keeps_start(paths, cfg_beside, item, radio):
    first = start_target(paths, cfg_beside, item, "plugins/radio")
    commit_file(radio, "work.txt")
    run_git(radio, "switch", "main")
    again = start_target(paths, cfg_beside, item, "plugins/radio")
    assert again.start == first.start
    assert current_branch(radio) == BRANCH
    assert read_targets(item.path) == [again]


def test_start_refuses_a_target_on_another_items_branch(paths, cfg_beside, item, radio):
    run_git(radio, "switch", "-c", OTHER)
    with pytest.raises(GitError, match="FIX-2-other"):
        start_target(paths, cfg_beside, item, "plugins/radio")
    assert current_branch(radio) == OTHER
    assert read_targets(item.path) == []


def test_check_on_branch_is_ok(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    result = check_target(paths, item, "plugins/radio")
    assert result.ok and result.on == BRANCH and result.stray == []


def test_check_without_a_target_entry_names_the_path(paths, item, radio):
    with pytest.raises(ValueError, match="plugins/radio.*target start"):
        check_target(paths, item, "plugins/radio")


def test_check_detached_fix_switches_back(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    run_git(radio, "switch", "--detach")
    assert not check_target(paths, item, "plugins/radio").ok
    assert current_branch(radio) is None
    fixed = check_target(paths, item, "plugins/radio", fix=True)
    assert fixed.ok and fixed.on == BRANCH and current_branch(radio) == BRANCH


def test_check_lists_stray_commits_without_applying(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    branch_head = run_git(radio, "rev-parse", BRANCH)
    run_git(radio, "switch", "--detach")
    stray = commit_file(radio, "stray.txt")
    result = check_target(paths, item, "plugins/radio", fix=True)
    assert result.ok and result.stray == [stray]
    assert current_branch(radio) == BRANCH
    assert run_git(radio, "rev-parse", BRANCH) == branch_head
    assert not (radio / "stray.txt").exists()


def test_check_fix_reports_a_switch_git_refuses(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    commit_file(radio, "clash.txt", "on branch\n")
    run_git(radio, "switch", "--detach", "main")
    (radio / "clash.txt").write_text("local\n", encoding="utf-8")
    run_git(radio, "add", "clash.txt")
    result = check_target(paths, item, "plugins/radio", fix=True)
    assert not result.ok and result.detail and current_branch(radio) is None


def test_check_fix_leaves_another_items_branch_alone(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    run_git(radio, "switch", "-c", OTHER)
    result = check_target(paths, item, "plugins/radio", fix=True)
    assert not result.ok and "FIX-2-other" in result.detail
    assert current_branch(radio) == OTHER


def test_finish_returns_to_base_and_deletes_merged_branch(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    assert finish_target(paths, item, "plugins/radio", delete_branch=True) == "main"
    assert current_branch(radio) == "main"
    assert run_git(radio, "branch", "--list", BRANCH) == ""


def test_finish_without_delete_keeps_the_branch(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    assert finish_target(paths, item, "plugins/radio") == "main"
    assert BRANCH in run_git(radio, "branch", "--list", BRANCH)


def test_finish_keeps_unmerged_branch(paths, cfg_beside, item, radio):
    start_target(paths, cfg_beside, item, "plugins/radio")
    commit_file(radio, "work.txt")
    with pytest.raises(GitError):
        finish_target(paths, item, "plugins/radio", delete_branch=True)
    assert BRANCH in run_git(radio, "branch", "--list", BRANCH)
    assert current_branch(radio) == "main"


def test_diff_has_a_section_per_target(paths, cfg_beside, item, radio, product):
    a = start_target(paths, cfg_beside, item, "plugins/radio")
    b = start_target(paths, cfg_beside, item, ".")
    commit_file(radio, "radio-change.txt")
    commit_file(product, "root-change.txt")
    text = target_diff(paths, item)
    assert f"### plugins/radio ({a.start[:10]}..{run_git(radio, 'rev-parse', 'HEAD')[:10]})" in text
    assert f"### . ({b.start[:10]}.." in text
    assert "radio-change.txt" in text and "root-change.txt" in text
    assert text.index("### plugins/radio") < text.index("radio-change.txt") < text.index("### . (")
    assert target_heads(paths, item) == {
        "plugins/radio": run_git(radio, "rev-parse", "HEAD"),
        ".": run_git(product, "rev-parse", "HEAD"),
    }


def test_default_base_from_origin_head(git_repo, cfg):
    run_git(git_repo, "switch", "-q", "-c", "develop")
    run_git(git_repo, "push", "-q", "origin", "develop")
    assert default_base(git_repo, cfg, ".") == "main"  # no origin/HEAD: the project's base
    run_git(git_repo, "remote", "set-head", "origin", "develop")
    assert default_base(git_repo, cfg, ".") == "develop"
    own = dataclasses.replace(cfg, targets={".": TargetConfig(base_branch="release")})
    assert default_base(git_repo, own, ".") == "release"


def test_target_settings_fall_back_to_the_project(cfg):
    own = dataclasses.replace(cfg, targets={"ui": TargetConfig(verify_quick="ui-test", builds="ask")})
    ui = target_settings(own, "ui")
    assert (ui.verify_quick, ui.verify_full, ui.builds, ui.base_branch) == ("ui-test", "pytest", "ask", None)
    other = target_settings(own, "lib/shared")
    assert (other.verify_quick, other.verify_full, other.builds) == ("pytest -q", "pytest", "allow")


def test_targets_file_round_trips(tmp_path):
    states = [TargetState("plugins/radio", BRANCH, "main", "a" * 40), TargetState(".", BRANCH, "main", "b" * 40)]
    write_targets(tmp_path, states)
    assert read_targets(tmp_path) == states
    assert read_targets(tmp_path / "missing") == []


def test_cli_target_check_exit_codes(paths, cfg_beside, item, radio, product, records_repo, capsys):
    (records_repo / "sw-factory.yaml").write_text(
        f"project: demo\napprovers: [owner]\nverify:\n  quick: x\n  full: y\nlayout: beside\n"
        f"product_root: {product.as_posix()}\n",
        encoding="utf-8",
    )
    project = ["--project", str(records_repo)]
    assert cli.main(["target", "start", "FIX-1", "plugins/radio", *project]) == 0
    assert json.loads(capsys.readouterr().out)["branch"] == BRANCH
    assert cli.main(["target", "check", "FIX-1", *project]) == 0
    assert json.loads(capsys.readouterr().out)["targets"][0]["ok"] is True
    run_git(radio, "switch", "--detach")
    assert cli.main(["target", "check", "FIX-1", "plugins/radio", *project]) == 1
    assert json.loads(capsys.readouterr().out)["targets"][0]["ok"] is False
    assert cli.main(["target", "check", "FIX-1", "plugins/radio", "--fix", *project]) == 0
    assert current_branch(radio) == BRANCH
    capsys.readouterr()
    assert cli.main(["target", "list", "FIX-1", *project]) == 0
    listed = json.loads(capsys.readouterr().out)["targets"][0]
    assert listed["path"] == "plugins/radio" and listed["head"] == run_git(radio, "rev-parse", "HEAD")
    assert cli.main(["target", "diff", "FIX-1", *project]) == 0
    assert "### plugins/radio (" in capsys.readouterr().out
    assert cli.main(["target", "finish", "FIX-1", "plugins/radio", *project]) == 0
    assert json.loads(capsys.readouterr().out)["on"] == "main"
    assert cli.main(["target", "check", "FIX-1", "elsewhere", *project]) == 2
