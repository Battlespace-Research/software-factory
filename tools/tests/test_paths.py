"""Tests for swfactory.paths: which paths are documents, tests and rule files, and which work item a commit names."""
from __future__ import annotations

from pathlib import Path

import pytest

from swfactory.gitutil import run_git
from swfactory.paths import commits_by_item, is_document, is_rule_file, is_test_or_document, work_ids_of


@pytest.mark.parametrize("path", [
    "README.md", "docs/guide/setup.rst", "notes/plan.adoc", "CHANGES.markdown", "sw-factory/work/FEA-1-x/spec.md",
    "sw-factory/baseline/flaky-tests.md", "docs/Design.MD",
])
def test_documents(path):
    assert is_document(path) and is_test_or_document(path)


@pytest.mark.parametrize("path", [
    "src/app.py", "requirements.txt", "CMakeLists.txt", "docs/conf.py", "chart/values.yaml", "Dockerfile",
    "tests/test_app.py",
])
def test_not_documents(path):
    assert not is_document(path)


@pytest.mark.parametrize("path", [
    "tests/test_app.py", "src/test/java/AppTest.java", "pkg/__tests__/a.js", "spec/models/user_spec.rb",
    "web/src/app.test.ts", "web/src/app.spec.ts", "go/pkg/app_test.go", "test_tool.py", "Lib.Tests/WidgetTests.cs",
    "src/WidgetTest.cs",
])
def test_tests_are_not_code(path):
    assert is_test_or_document(path)


@pytest.mark.parametrize("path", [
    "src/app.py", "src/contest.py", "src/Manifest.cs", "src/latest/app.py", "src/attest.go", "src/protest_list.py",
])
def test_code_is_code(path):
    assert not is_test_or_document(path)


def test_a_folder_named_like_a_test_marks_tests_but_a_file_name_alone_must_match_a_pattern():
    assert not is_test_or_document("src/contest.py")
    assert is_test_or_document("src/testing/helpers.py")


@pytest.mark.parametrize("path, expected", [
    ("CLAUDE.md", True), ("AGENTS.md", True), ("web/CLAUDE.md", True), ("REVIEW.md", True), ("sw-factory.yaml", True),
    ("sw-factory/lessons.md", True), ("sw-factory/baseline/expected-failures.md", True), ("TAILORING.md", True),
    ("docs/REVIEW.md", False), ("config/sw-factory.yaml", False), ("README.md", False), ("src/app.py", False),
    ("docs/TAILORING.md", False),
])
def test_rule_files(path, expected):
    assert is_rule_file(path) is expected


@pytest.mark.parametrize("trailers, ids", [
    ("", set()), ("FEA-3", {"FEA-3"}), ("FEA-3/T2", {"FEA-3"}), ("EPIC-2/M1-T3,FIX-4", {"EPIC-2", "FIX-4"}),
    (" FEA-3/T1 , ", {"FEA-3"}),
])
def test_work_ids_of(trailers, ids):
    assert work_ids_of(trailers) == ids


def commit(repo: Path, rel: str, text: str, message: str, *trailers: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    run_git(repo, "add", "--", rel)
    args = ["commit", "-q", "-m", message]
    for trailer in trailers:
        args += ["--trailer", trailer]
    run_git(repo, *args)
    return run_git(repo, "rev-parse", "HEAD")


def test_commits_by_item_names_each_commits_items_and_paths_oldest_first(git_repo):
    start = run_git(git_repo, "rev-parse", "HEAD")
    first = commit(git_repo, "src/a.py", "a\n", "FEA-1 T1: a", "Factory-Work: FEA-1/T1")
    second = commit(git_repo, "src/b.py", "b\n", "FIX-2: b", "Factory-Work: FIX-2")
    third = commit(git_repo, "src/c é.py", "c\n", "no trailer")
    commits = commits_by_item(git_repo, f"{start}..HEAD")
    assert commits == [
        (first, {"FEA-1"}, ["src/a.py"]),
        (second, {"FIX-2"}, ["src/b.py"]),
        (third, set(), ["src/c é.py"]),
    ]


def test_commits_by_item_leaves_out_merges(git_repo):
    start = run_git(git_repo, "rev-parse", "HEAD")
    run_git(git_repo, "switch", "-q", "-c", "side")
    side = commit(git_repo, "src/side.py", "s\n", "side", "Factory-Work: FEA-9/T1")
    run_git(git_repo, "switch", "-q", "main")
    main = commit(git_repo, "src/main.py", "m\n", "main", "Factory-Work: FEA-8")
    run_git(git_repo, "merge", "-q", "--no-ff", "-m", "merge side", "side")
    shas = [sha for sha, _, _ in commits_by_item(git_repo, f"{start}..HEAD")]
    assert sorted(shas) == sorted([side, main])
