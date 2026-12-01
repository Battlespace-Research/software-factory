"""Finding a project from any folder: in-repo, beside its product, or with records elsewhere."""
from __future__ import annotations

from pathlib import Path

import pytest

from swfactory.cli import build_parser, project_from_option
from swfactory.locate import ProjectPaths, find_project
from swfactory.tracks import find_project_root


def beside(tmp_path: Path) -> Path:
    product = tmp_path / "product"
    records = product / ".sw-factory"
    (product / "plugins" / "radio" / "src").mkdir(parents=True)
    (records / "sw-factory" / "work").mkdir(parents=True)
    (records / "sw-factory.yaml").write_text("layout: beside\n", encoding="utf-8")
    return product


def test_from_product_root(tmp_path):
    product = beside(tmp_path)
    p = find_project(product)
    assert (p.records, p.root, p.layout) == ((product / ".sw-factory").resolve(), product.resolve(), "beside")


def test_from_a_target_subfolder(tmp_path):
    product = beside(tmp_path)
    assert find_project(product / "plugins" / "radio" / "src") == find_project(product)


def test_from_inside_the_records_work_folder(tmp_path):
    product = beside(tmp_path)
    assert find_project(product / ".sw-factory" / "sw-factory" / "work") == find_project(product)


def test_product_root_setting_is_respected(tmp_path):
    product = tmp_path / "product"
    product.mkdir()
    records = tmp_path / "records"
    records.mkdir()
    (records / "sw-factory.yaml").write_text("layout: beside\nproduct_root: ../product\n", encoding="utf-8")
    p = find_project(records)
    assert p.records == records.resolve()
    assert p.root == product.resolve()


def test_in_repo_project_unchanged(tmp_path):
    repo = tmp_path / "repo"
    (repo / "src").mkdir(parents=True)
    (repo / "sw-factory.yaml").write_text("project: x\n", encoding="utf-8")
    p = find_project(repo / "src")
    assert p.records == p.root == repo.resolve() and p.layout == "in-repo"
    assert find_project_root(repo / "src") == repo.resolve()


def test_find_project_root_is_the_records_folder(tmp_path):
    product = beside(tmp_path)
    assert find_project_root(product) == (product / ".sw-factory").resolve()


def test_no_project_raises(tmp_path):
    with pytest.raises(FileNotFoundError, match="nothing_here"):
        find_project(tmp_path / "nothing_here")


def test_project_from_option(tmp_path, monkeypatch):
    product = beside(tmp_path)
    expected = find_project(product)
    assert project_from_option(product) == expected
    assert project_from_option(product / ".sw-factory" / "sw-factory.yaml") == expected
    monkeypatch.chdir(product / "plugins")
    assert project_from_option(None) == expected
    assert isinstance(expected, ProjectPaths)


@pytest.mark.parametrize("command", [["approve", "FEA-1", "spec"], ["gate", "FEA-1"]])
def test_approve_and_gate_take_project_option(command, tmp_path):
    args = build_parser().parse_args([*command, "--project", str(tmp_path), *_required(command[0])])
    assert args.project == tmp_path


def _required(command: str) -> list[str]:
    if command == "approve":
        return ["--rev", "1", "--quote", "q", "--approver", "a", "--commit", "c"]
    return ["--spot-check", "s"]
