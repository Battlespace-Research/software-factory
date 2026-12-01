"""Kinds of paths in a project, as the factory tells them apart: documents, tests, the project's rule files, and
the commits of one work item.

Paths are as git prints them: from the repository root, with ``/``.
"""
from __future__ import annotations

import re
from pathlib import Path

from swfactory.gitutil import run_git

WORK_ROOT = "sw-factory/"
# The factory's settings and the project's rules for its agents and reviewers (F29). Files under sw-factory/
# (work items, lessons, the test baselines) are factory bookkeeping, not product code, wherever they are.
RULE_FILE_NAMES = ("CLAUDE.md", "AGENTS.md")  # at any depth: a folder's own rules
ROOT_RULE_FILES = ("REVIEW.md", "TAILORING.md", "sw-factory.yaml")

_TEST_FOLDERS = {"test", "tests", "testing", "__tests__", "spec", "specs"}
_TEST_FILE = re.compile(r"test_.+|.+_test\.[^.]+|.+\.(?:test|spec)\.[^.]+|.+Tests?\.[^.]+")
_DOCUMENT_SUFFIXES = (".md", ".markdown", ".rst", ".adoc")
_FACTORY_WORK = "Factory-Work"


def is_document(path: str) -> bool:
    """Whether ``path`` is a document rather than code, a test, configuration or a build file: a Markdown,
    reStructuredText or AsciiDoc file, or anything under ``sw-factory/``. Plain ``.txt`` files are not counted,
    because build and dependency files use that suffix too."""
    return path.startswith(WORK_ROOT) or path.rsplit("/", 1)[-1].lower().endswith(_DOCUMENT_SUFFIXES)


def is_test_or_document(path: str) -> bool:
    """Whether ``path`` is a test or a document rather than code: a document (``is_document``); a file under a folder
    named ``test``, ``tests``, ``testing``, ``__tests__``, ``spec`` or ``specs``; or a file named ``test_*``,
    ``*_test.*``, ``*.test.*``, ``*.spec.*``, ``*Test.*`` or ``*Tests.*``."""
    if is_document(path):
        return True
    *folders, name = path.split("/")
    return any(folder.lower() in _TEST_FOLDERS for folder in folders) or bool(_TEST_FILE.fullmatch(name))


def is_rule_file(path: str) -> bool:
    """Whether ``path`` is one of the project's rule files: a ``CLAUDE.md`` or ``AGENTS.md`` in any folder, the root
    ``REVIEW.md``, ``TAILORING.md`` or ``sw-factory.yaml``, or anything under ``sw-factory/`` (lessons, baselines, work
    items)."""
    return (
        path.startswith(WORK_ROOT)
        or path in ROOT_RULE_FILES
        or path.rsplit("/", 1)[-1] in RULE_FILE_NAMES
    )


def work_ids_of(trailers: str) -> set[str]:
    """The work ids a commit's ``Factory-Work`` trailer values name: ``FEA-3`` for ``FEA-3`` and ``FEA-3/T2``."""
    return {value.strip().split("/", 1)[0] for value in trailers.split(",") if value.strip()}


def commits_by_item(repo: Path, revisions: str) -> list[tuple[str, set[str], list[str]]]:
    """Every non-merge commit in ``revisions`` (a range such as ``A..HEAD``, or ``HEAD``), oldest first, as
    ``(sha, the work ids its Factory-Work trailers name, the paths it changed)``. A commit without the trailer names
    no work item."""
    marker = "\x01"
    listing = run_git(
        repo,
        "-c", "core.quotePath=false",
        "log", "--reverse", "--no-merges", "--no-renames", "--name-only",
        f"--format={marker}%H%x09%(trailers:key={_FACTORY_WORK},valueonly,separator=%x2C)",
        revisions,
    )
    commits: list[tuple[str, set[str], list[str]]] = []
    for line in listing.splitlines():
        if line.startswith(marker):
            sha, _, trailers = line[1:].partition("\t")
            commits.append((sha, work_ids_of(trailers), []))
        elif line.strip() and commits:
            commits[-1][2].append(line)
    return commits
