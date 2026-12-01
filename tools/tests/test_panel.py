"""Tests for swfactory.panel (combining lens reviews into one verdict) and the ``sw-factory panel`` command."""
from __future__ import annotations

import io
import json
import subprocess
import sys
from pathlib import Path

import pytest

from swfactory import cli
from swfactory.panel import (
    Finding,
    PanelResult,
    combine,
    latest_passing_commit,
    lenses_to_run,
    parse_target_commits,
    render_panel_summary,
    review_path,
    write_panel_summary,
)
from swfactory.verdict import panel_path

HEADER = "| ID | Severity | Location | Finding | Fix |\n|---|---|---|---|---|\n"
PASS = "VERDICT: PASS\n"
STAMP = (
    "<!-- factory: role=lens-security vendor=openai model=gpt-6.1-sol effort=xhigh "
    "sandbox=read-only at=2026-10-20T12:00:00Z -->"
)


def changes(*rows: str) -> str:
    return "VERDICT: CHANGES\n## Findings\n" + HEADER + "".join(row + "\n" for row in rows)


def passing(*rows: str) -> str:
    return "VERDICT: PASS\n## Findings\n" + HEADER + "".join(row + "\n" for row in rows)


def row(id_: str, severity: str, summary: str = "it is broken", where: str = "a.py:1", fix: str = "fix it") -> str:
    return f"| {id_} | {severity} | {where} | {summary} | {fix} |"


def write_review(work: Path, task: str, rnd: int, lens: str, text: str | bytes) -> Path:
    path = review_path(work, task, rnd, lens)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
    return path


FIX_LENSES = ["correctness", "security"]
FEATURE_LENSES = ["correctness", "security", "maintainability"]


# --------------------------------------------------------------------------- combine

def test_combine_all_lenses_pass(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc123")
    assert result == PanelResult("PASS", [], [], [], {}, "abc123", [])


def test_combine_missing_lens_incomplete(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "INCOMPLETE" and result.missing == ["security"] and result.invalid == {}


def test_combine_invalid_lens_incomplete(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", "oops")
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "INCOMPLETE" and "security" in result.invalid and result.missing == []
    assert "T1-r1-security.md" in result.invalid["security"] and "VERDICT" in result.invalid["security"]


def test_combine_empty_file_is_invalid_not_a_pass(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", b"")
    assert combine(tmp_path, "T1", 1, FIX_LENSES, "abc").verdict == "INCOMPLETE"


def test_combine_findings_written_as_a_bullet_list_are_invalid_not_a_pass(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", "VERDICT: PASS\n## Findings\n- R1 major a.py:1 the loop never ends\n")
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "INCOMPLETE" and result.missing == [] and result.blocking == []
    assert list(result.invalid) == ["correctness"]
    assert "T1-r1-correctness.md" in result.invalid["correctness"] and "write a table" in result.invalid["correctness"]


def test_combine_file_that_is_not_utf8_is_invalid(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", b"VERDICT: PASS\n\xff\xfe")
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "INCOMPLETE" and "UTF-8" in result.invalid["security"]


def test_combine_a_review_path_that_is_a_folder_is_invalid(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    review_path(tmp_path, "T1", 1, "security").mkdir()
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "INCOMPLETE" and "security" in result.invalid


def test_combine_every_lens_missing(tmp_path):
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert (result.verdict, result.missing) == ("INCOMPLETE", ["correctness", "security"])


def test_combine_major_blocks(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "CHANGES" and result.blocking[0][0] == "correctness"
    assert result.blocking == [("correctness", Finding("R1", "major", "a.py:1", "it is broken", "fix it"))]


def test_combine_blocker_blocks(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", changes(row("R1", "blocker")))
    assert combine(tmp_path, "T1", 1, FIX_LENSES, "abc").verdict == "CHANGES"


def test_combine_blocking_lists_follow_lens_order_then_file_order(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major"), row("R2", "blocker")))
    write_review(tmp_path, "T1", 1, "security", changes(row("R1", "major", where="b.py:2")))
    result = combine(tmp_path, "T1", 1, ["security", "correctness"], "abc")
    assert [(lens, f.id) for lens, f in result.blocking] == [("security", "R1"), ("correctness", "R1"), ("correctness", "R2")]


def test_minor_and_nit_findings_do_not_block(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", passing(row("R1", "minor"), row("R2", "nit")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert (result.verdict, result.blocking, result.follow_ups) == ("PASS", [], [])


def test_a_pass_verdict_with_a_major_finding_still_blocks(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", passing(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "CHANGES" and len(result.blocking) == 1


def test_changes_without_a_blocker_or_major_warns_and_is_still_changes(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "minor")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "CHANGES" and result.blocking == []
    assert len(result.warnings) == 1 and result.warnings[0].startswith("correctness:")


def test_changes_with_no_findings_at_all_warns_and_is_still_changes(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", "VERDICT: CHANGES\n")
    write_review(tmp_path, "T1", 1, "security", PASS)
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "CHANGES" and len(result.warnings) == 1


def test_changes_with_a_major_finding_raises_no_warning(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    assert combine(tmp_path, "T1", 1, FIX_LENSES, "abc").warnings == []


def test_maintainability_major_becomes_follow_up(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 1, "maintainability", changes(row("R1", "major")))
    result = combine(tmp_path, "T1", 1, FEATURE_LENSES, "abc")
    assert result.verdict == "PASS" and result.blocking == []
    assert result.follow_ups == [("maintainability", Finding("R1", "major", "a.py:1", "it is broken", "fix it"))]


def test_every_maintainability_finding_is_a_follow_up_whatever_its_severity(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 1, "maintainability",
                 changes(row("R1", "blocker"), row("R2", "major"), row("R3", "minor"), row("R4", "nit")))
    result = combine(tmp_path, "T1", 1, FEATURE_LENSES, "abc")
    assert result.verdict == "PASS" and [f.id for _, f in result.follow_ups] == ["R1", "R2", "R3", "R4"]


def test_maintainability_changes_with_only_minor_findings_does_not_block(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 1, "maintainability", changes(row("R1", "minor")))
    result = combine(tmp_path, "T1", 1, FEATURE_LENSES, "abc")
    assert result.verdict == "PASS" and len(result.follow_ups) == 1 and len(result.warnings) == 1


def test_other_lenses_still_block_next_to_maintainability(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 1, "maintainability", changes(row("R1", "major")))
    result = combine(tmp_path, "T1", 1, FEATURE_LENSES, "abc")
    assert result.verdict == "CHANGES" and len(result.blocking) == 1 and len(result.follow_ups) == 1


def test_a_project_lens_blocks_like_any_other_non_maintainability_lens(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "ux", changes(row("R1", "major")))
    assert combine(tmp_path, "T1", 1, ["correctness", "ux"], "abc").verdict == "CHANGES"


def test_incomplete_wins_over_changes_but_keeps_what_was_found(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "INCOMPLETE" and result.missing == ["security"] and len(result.blocking) == 1


def test_combine_reads_only_the_named_task_and_round(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 2, "correctness", PASS)
    write_review(tmp_path, "T1", 2, "security", PASS)
    write_review(tmp_path, "T2", 2, "correctness", changes(row("R1", "major")))
    assert combine(tmp_path, "T1", 2, FIX_LENSES, "abc").verdict == "PASS"


def test_combine_reads_stamped_markdown_and_stamped_json_files(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")) + "\n" + STAMP + "\n")
    as_json = {"verdict": "PASS", "findings": [], "prior": [{"id": "R1", "status": "fixed"}]}
    write_review(tmp_path, "T1", 1, "security", json.dumps(as_json) + "\n" + STAMP + "\n")
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc")
    assert result.verdict == "CHANGES" and result.invalid == {} and len(result.blocking) == 1


def test_combine_reads_crlf_and_bom_files(tmp_path):
    text = "﻿" + changes(row("R1", "major")).replace("\n", "\r\n")
    write_review(tmp_path, "T1", 1, "correctness", text)
    write_review(tmp_path, "T1", 1, "security", "﻿VERDICT: PASS\r\n")
    assert combine(tmp_path, "T1", 1, FIX_LENSES, "abc").verdict == "CHANGES"


def test_combine_carries_parse_warnings_with_the_lens_name(tmp_path):
    nits = "".join(row(f"R{i}", "nit") + "\n" for i in range(1, 4))
    write_review(tmp_path, "T1", 1, "correctness", "VERDICT: PASS\n## Findings\n" + HEADER + nits)
    write_review(tmp_path, "T1", 1, "security", PASS)
    assert combine(tmp_path, "T1", 1, FIX_LENSES, "abc").warnings == []
    result = combine(tmp_path, "T1", 1, FIX_LENSES, "abc", nit_cap=2)
    assert len(result.warnings) == 1 and result.warnings[0].startswith("correctness:") and "3 nits" in result.warnings[0]


def test_combine_a_repeated_lens_counts_once(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    result = combine(tmp_path, "T1", 1, ["correctness", "correctness"], "abc")
    assert len(result.blocking) == 1


def test_combine_without_lenses_is_an_error_not_a_pass(tmp_path):
    with pytest.raises(ValueError, match="lens"):
        combine(tmp_path, "T1", 1, [], "abc")


# --------------------------------------------------------------------------- summary

def result_with_everything() -> PanelResult:
    return PanelResult(
        verdict="CHANGES",
        blocking=[("correctness", Finding("R1", "major", "a.py:1", "it is broken", "fix it"))],
        follow_ups=[("maintainability", Finding("R2", "nit", "b.py:2", "name", "rename"))],
        missing=[],
        invalid={},
        commit="abc123",
    )


def test_summary_records_commit_and_latest_passing(tmp_path):
    write_panel_summary(tmp_path, "T1", 1, PanelResult("PASS", [], [], [], {}, "abc"))
    assert latest_passing_commit(tmp_path) == "abc"


def test_summary_layout(tmp_path):
    path = write_panel_summary(tmp_path, "T1", 2, result_with_everything())
    assert path == panel_path(tmp_path, "T1", 2) == tmp_path / "reviews" / "T1-r2-panel.md"
    raw = path.read_bytes()
    assert b"\r" not in raw and raw.endswith(b"\n")
    lines = raw.decode("utf-8").splitlines()
    assert lines[0] == "VERDICT: CHANGES" and lines[1] == "Commit: abc123" and lines[2] == ""
    assert lines.index("## Blocking") < lines.index("## Follow-ups") < lines.index("## Missing")
    assert "| correctness | R1 | major | a.py:1 | it is broken | fix it |" in lines
    assert "| maintainability | R2 | nit | b.py:2 | name | rename |" in lines


def test_summary_without_findings_says_none(tmp_path):
    text = write_panel_summary(tmp_path, "T1", 1, PanelResult("PASS", [], [], [], {}, "abc")).read_text(encoding="utf-8")
    assert text.splitlines()[:2] == ["VERDICT: PASS", "Commit: abc"]
    assert text.count("None.") == 5  # blocking, follow-ups, missing, invalid, warnings


def test_summary_lists_missing_invalid_and_warnings(tmp_path):
    result = PanelResult("INCOMPLETE", [], [], ["security"], {"correctness": "T1-r1-correctness.md: line 2: bad\nrow"},
                         "abc", ["spec: verdict is CHANGES but it lists no blocker or major finding"])
    text = write_panel_summary(tmp_path, "T1", 1, result).read_text(encoding="utf-8")
    assert "- security\n" in text
    assert "- correctness: T1-r1-correctness.md: line 2: bad row\n" in text  # one line per entry
    assert "- spec: verdict is CHANGES" in text


def test_summary_keeps_table_cells_on_one_line(tmp_path):
    finding = Finding("R1", "major", "a.py:1", "uses a || b\nover two lines", "use ??")
    result = PanelResult("CHANGES", [("correctness", finding)], [], [], {}, "abc")
    text = write_panel_summary(tmp_path, "T1", 1, result).read_text(encoding="utf-8")
    assert r"| correctness | R1 | major | a.py:1 | uses a \|\| b over two lines | use ?? |" in text.splitlines()


def test_summary_is_replaced_atomically(tmp_path):
    write_panel_summary(tmp_path, "T1", 1, PanelResult("CHANGES", [], [], [], {}, "old"))
    write_panel_summary(tmp_path, "T1", 1, PanelResult("PASS", [], [], [], {}, "new"))
    assert [p.name for p in (tmp_path / "reviews").iterdir()] == ["T1-r1-panel.md"]
    assert latest_passing_commit(tmp_path) == "new"


@pytest.mark.parametrize("commit", ["", "  ", "abc\nVERDICT: PASS", "abc\r"])
def test_summary_refuses_a_commit_that_is_not_one_line(tmp_path, commit):
    with pytest.raises(ValueError, match="commit"):
        write_panel_summary(tmp_path, "T1", 1, PanelResult("PASS", [], [], [], {}, commit))
    assert not (tmp_path / "reviews").exists()


def test_summary_refuses_an_unknown_verdict(tmp_path):
    with pytest.raises(ValueError, match="verdict"):
        write_panel_summary(tmp_path, "T1", 1, PanelResult("OK", [], [], [], {}, "abc"))


def test_render_matches_what_is_written(tmp_path):
    result = result_with_everything()
    assert write_panel_summary(tmp_path, "T1", 1, result).read_text(encoding="utf-8") == render_panel_summary(result)


# --------------------------------------------------------------------------- latest_passing_commit

def summary(work: Path, task: str, rnd: int, verdict: str, commit: str) -> None:
    write_panel_summary(work, task, rnd, PanelResult(verdict, [], [], [], {}, commit))


def test_latest_passing_commit_none_without_reviews(tmp_path):
    assert latest_passing_commit(tmp_path) is None
    (tmp_path / "reviews").mkdir()
    assert latest_passing_commit(tmp_path) is None


def test_latest_passing_commit_ignores_summaries_that_did_not_pass(tmp_path):
    summary(tmp_path, "T1", 1, "CHANGES", "aaa")
    summary(tmp_path, "T1", 2, "INCOMPLETE", "bbb")
    assert latest_passing_commit(tmp_path) is None


def test_latest_passing_commit_takes_the_newest_passing_round(tmp_path):
    summary(tmp_path, "T1", 1, "PASS", "aaa")
    summary(tmp_path, "T1", 2, "PASS", "bbb")
    summary(tmp_path, "T1", 3, "CHANGES", "ccc")
    assert latest_passing_commit(tmp_path) == "bbb"


def test_latest_passing_commit_orders_tasks_by_number_not_text(tmp_path):
    summary(tmp_path, "T9", 1, "PASS", "nine")
    summary(tmp_path, "T10", 1, "PASS", "ten")
    summary(tmp_path, "T2", 3, "PASS", "two")
    assert latest_passing_commit(tmp_path) == "ten"


def test_latest_passing_commit_orders_milestone_tasks(tmp_path):
    summary(tmp_path, "M1-T3", 1, "PASS", "m1t3")
    summary(tmp_path, "M2-T1", 1, "PASS", "m2t1")
    summary(tmp_path, "M1-T3a", 1, "PASS", "m1t3a")
    assert latest_passing_commit(tmp_path) == "m2t1"
    summary(tmp_path, "M2-T1", 2, "CHANGES", "later")
    assert latest_passing_commit(tmp_path) == "m2t1"


def test_latest_passing_commit_skips_files_that_are_not_valid_summaries(tmp_path):
    summary(tmp_path, "T1", 1, "PASS", "good")
    reviews = tmp_path / "reviews"
    (reviews / "T2-r1-panel.md").write_text("VERDICT: PASS\n", encoding="utf-8")  # no Commit line
    (reviews / "T3-r1-panel.md").write_text("VERDICT: PASS\nCommit:\n", encoding="utf-8")
    (reviews / "T4-r1-panel.md").write_text("nonsense", encoding="utf-8")
    (reviews / "T5-r1-panel.md").write_bytes(b"VERDICT: PASS\nCommit: \xff\n")
    (reviews / "T6-r1-correctness.md").write_text("VERDICT: PASS\nCommit: not-a-panel\n", encoding="utf-8")
    (reviews / "notes-panel.md").write_text("VERDICT: PASS\nCommit: not-a-round\n", encoding="utf-8")
    assert latest_passing_commit(tmp_path) == "good"


def test_latest_passing_commit_reads_a_hand_edited_summary(tmp_path):
    reviews = tmp_path / "reviews"
    reviews.mkdir()
    (reviews / "T1-r1-panel.md").write_bytes(b"\xef\xbb\xbfVERDICT: PASS\r\nCommit: abc\r\n")
    assert latest_passing_commit(tmp_path) == "abc"


# --------------------------------------------------------------------------- the sw-factory panel command

REVIEW_MD = """\
---
lenses: [correctness, security, maintainability, spec]
tracks:
  fix: [correctness, security]
  feature: [correctness, security, maintainability]
  epic: [correctness, security, maintainability, spec]
nit_cap: %d
---
## Lens: correctness
- logic
## Lens: security
- inputs
## Lens: maintainability
- naming
## Lens: spec
- requirements
"""


def make_project(tmp_path: Path, work_name: str = "FIX-1-demo", nit_cap: int = 5) -> Path:
    root = tmp_path / "proj"
    (root / "sw-factory" / "work" / work_name).mkdir(parents=True)
    (root / "sw-factory.yaml").write_text("project: demo\n", encoding="utf-8")
    (root / "REVIEW.md").write_text(REVIEW_MD % nit_cap, encoding="utf-8")
    return root / "sw-factory" / "work" / work_name


def run_panel(work: Path, *extra: str, task: str = "T1", rnd: str = "1") -> int:
    return cli.main(["panel", "combine", str(work), "--task", task, "--round", rnd, *extra])


def git(repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True, text=True).stdout.strip()


def test_cli_commands_include_panel():
    assert "panel" in cli.COMMANDS


def test_cli_panel_pass_exits_0(tmp_path, capsys):
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", PASS)
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work, "--commit", "abc123") == 0
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "VERDICT: PASS" and "T1-r1-panel.md" in out
    assert latest_passing_commit(work) == "abc123"


def test_cli_panel_changes_exits_1(tmp_path, capsys):
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work, "--commit", "abc") == 1
    assert capsys.readouterr().out.splitlines()[0] == "VERDICT: CHANGES"
    assert panel_path(work, "T1", 1).read_text(encoding="utf-8").startswith("VERDICT: CHANGES\nCommit: abc\n")


def test_cli_panel_incomplete_exits_2(tmp_path, capsys):
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", PASS)
    assert run_panel(work, "--commit", "abc") == 2
    out = capsys.readouterr().out
    assert out.splitlines()[0] == "VERDICT: INCOMPLETE" and "- security" in out


def test_cli_panel_uses_the_lens_set_of_the_work_items_track(tmp_path):
    work = make_project(tmp_path, "FEA-2-thing")
    write_review(work, "T1", 1, "correctness", PASS)
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work, "--commit", "abc") == 2  # a feature also needs maintainability
    write_review(work, "T1", 1, "maintainability", changes(row("R1", "major")))
    assert run_panel(work, "--commit", "abc") == 0  # and its findings are follow-ups, not blockers
    assert "| maintainability | R1 | major |" in panel_path(work, "T1", 1).read_text(encoding="utf-8")


def test_cli_panel_honours_the_projects_nit_cap(tmp_path, capsys):
    work = make_project(tmp_path, nit_cap=1)
    write_review(work, "T1", 1, "correctness", passing(row("R1", "nit"), row("R2", "nit")))
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work, "--commit", "abc") == 0
    assert "2 nits" in capsys.readouterr().out


def test_cli_panel_commit_defaults_to_the_full_sha_of_head(tmp_path):
    work = make_project(tmp_path)
    root = tmp_path / "proj"
    git(root, "init", "-q")
    git(root, "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
        "commit", "--allow-empty", "-q", "-m", "first")
    sha = git(root, "rev-parse", "HEAD")
    write_review(work, "T1", 1, "correctness", PASS)
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work) == 0
    assert len(sha) in (40, 64) and latest_passing_commit(work) == sha


def test_cli_panel_without_a_commit_outside_git_is_an_error(tmp_path, capsys, monkeypatch):
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", PASS)
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work) == 2
    assert "HEAD" in capsys.readouterr().err
    assert not panel_path(work, "T1", 1).exists()


@pytest.mark.parametrize("work_name", ["notes", "sw-factory", "fix-3"])
def test_cli_panel_needs_a_work_folder_name(tmp_path, capsys, work_name):
    work = make_project(tmp_path, work_name)
    assert run_panel(work, "--commit", "abc") == 2
    assert "work id" in capsys.readouterr().err


def test_cli_panel_names_the_work_folder_through_dots_in_the_path(tmp_path):
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", PASS)
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work / ".." / work.name, "--commit", "abc") == 0


def test_cli_panel_outside_a_project_is_an_error(tmp_path, capsys):
    work = tmp_path / "FIX-1-demo"
    work.mkdir()
    assert run_panel(work, "--commit", "abc") == 2
    assert "sw-factory.yaml" in capsys.readouterr().err


def test_cli_panel_missing_review_md_is_an_error(tmp_path, capsys):
    work = make_project(tmp_path)
    (tmp_path / "proj" / "REVIEW.md").unlink()
    assert run_panel(work, "--commit", "abc") == 2
    assert "REVIEW.md" in capsys.readouterr().err


def test_cli_panel_track_missing_from_review_md_is_an_error(tmp_path, capsys):
    work = make_project(tmp_path)
    (tmp_path / "proj" / "REVIEW.md").write_text(
        "---\nlenses: [correctness]\ntracks: {feature: [correctness]}\n---\n## Lens: correctness\n- x\n", encoding="utf-8")
    assert run_panel(work, "--commit", "abc") == 2
    assert "fix" in capsys.readouterr().err


def test_cli_panel_a_work_folder_that_does_not_exist_is_an_error_and_creates_nothing(tmp_path, capsys):
    make_project(tmp_path)
    missing = tmp_path / "proj" / "sw-factory" / "work" / "FIX-9-gone"
    assert run_panel(missing, "--commit", "abc") == 2
    assert not missing.exists() and "FIX-9-gone" in capsys.readouterr().err


def test_cli_panel_a_commit_that_is_not_one_line_is_an_error(tmp_path, capsys):
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", PASS)
    write_review(work, "T1", 1, "security", PASS)
    assert run_panel(work, "--commit", "abc\ndef") == 2
    assert "commit" in capsys.readouterr().err and not panel_path(work, "T1", 1).exists()


def test_cli_panel_bad_round_is_an_error(tmp_path, capsys):
    work = make_project(tmp_path)
    assert run_panel(work, "--commit", "abc", rnd="0") == 2
    assert "round" in capsys.readouterr().err


def test_cli_panel_prints_even_when_the_console_cannot_show_a_character(tmp_path, monkeypatch):
    work = make_project(tmp_path)
    write_review(work, "T1", 1, "correctness", changes(row("R1", "major", summary="loops forever → hang")))
    write_review(work, "T1", 1, "security", PASS)
    raw = io.BytesIO()
    console = io.TextIOWrapper(raw, encoding="ascii", write_through=True)
    monkeypatch.setattr(sys, "stdout", console)
    assert run_panel(work, "--commit", "abc") == 1  # the exit code carries the verdict; printing must not crash
    assert "loops forever ? hang" in raw.getvalue().decode("ascii")
    assert "→" in panel_path(work, "T1", 1).read_text(encoding="utf-8")  # the file keeps the real text


def test_cli_panel_without_a_subcommand_prints_help(capsys):
    assert cli.main(["panel"]) == 2
    assert "combine" in capsys.readouterr().out


# --------------------------------------------------------------------------- carried lenses (F22)

def test_round_one_runs_every_lens(tmp_path):
    assert lenses_to_run(tmp_path, "T1", 1, FEATURE_LENSES) == (FEATURE_LENSES, {})


def test_a_later_round_runs_only_the_lenses_that_blocked(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 1, "maintainability", passing(row("R1", "minor")))
    assert lenses_to_run(tmp_path, "T1", 2, FEATURE_LENSES) == (["correctness"], {"security": 1, "maintainability": 1})


def test_a_pass_with_a_major_finding_is_not_carried(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", passing(row("R1", "major")))
    assert lenses_to_run(tmp_path, "T1", 2, FIX_LENSES) == (["security"], {"correctness": 1})


def test_an_unreadable_or_missing_earlier_review_runs_again(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", "not a review\n")
    assert lenses_to_run(tmp_path, "T1", 2, FIX_LENSES) == (FIX_LENSES, {})


def test_a_pass_carries_through_rounds_it_did_not_run(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 2, "correctness", changes(row("R2", "major")))
    assert lenses_to_run(tmp_path, "T1", 3, FIX_LENSES) == (["correctness"], {"security": 1})


def test_fresh_runs_every_lens(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    assert lenses_to_run(tmp_path, "T1", 2, FIX_LENSES, fresh=True) == (FIX_LENSES, {})


def test_combine_counts_a_carried_pass_and_says_so(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", changes(row("R1", "major")))
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 2, "correctness", PASS)
    result = combine(tmp_path, "T1", 2, FIX_LENSES, "abc")
    assert result.verdict == "PASS" and result.missing == [] and result.carried == {"security": 1}
    assert "## Carried\n- security: passed in round 1, not run again\n" in render_panel_summary(result)


def test_combine_fresh_needs_every_lens(tmp_path):
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 2, "correctness", PASS)
    result = combine(tmp_path, "T1", 2, FIX_LENSES, "abc", fresh=True)
    assert result.verdict == "INCOMPLETE" and result.missing == ["security"]


def test_a_lens_that_ran_anyway_counts_with_its_new_review(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    write_review(tmp_path, "T1", 2, "security", changes(row("R2", "major")))
    write_review(tmp_path, "T1", 2, "correctness", PASS)
    result = combine(tmp_path, "T1", 2, FIX_LENSES, "abc")
    assert result.verdict == "CHANGES" and result.carried == {}


def test_a_round_after_a_passing_panel_runs_every_lens(tmp_path):
    # Every lens passed round 1; round 2 reviews a later fix (say after a failed tester try), so nobody may be skipped.
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    write_review(tmp_path, "T1", 1, "security", PASS)
    assert lenses_to_run(tmp_path, "T1", 2, FIX_LENSES) == (FIX_LENSES, {})
    assert combine(tmp_path, "T1", 2, FIX_LENSES, "abc").verdict == "INCOMPLETE"


# --------------------------------------------------------------------------- when a lens runs (F26)

from swfactory.panel import code_lines, latest_reviewed_commit, rule_lenses  # noqa: E402
from swfactory.reviewmd import LensRule  # noqa: E402

FEATURE_RULES = {
    "security": LensRule("surface"),
    "maintainability": LensRule("code-lines", 300),
    "spec": LensRule("last-task"),
}
ALL_FOUR = ["correctness", "security", "maintainability", "spec"]


def test_rule_lenses_without_rules_runs_every_lens():
    assert rule_lenses(ALL_FOUR, {}) == (ALL_FOUR, {}, [])


def test_rule_lenses_keeps_conditional_lenses_off_an_ordinary_task():
    run, off, whole = rule_lenses(ALL_FOUR, FEATURE_RULES, lines=120)
    assert run == ["correctness"] and whole == []
    assert off == {
        "security": "surface: the task touches no security surface",
        "maintainability": "code-lines>300: the change has 120 lines of code",
        "spec": "last-task: it reviews the item's (or milestone's) last task",
    }


def test_rule_lenses_runs_each_lens_when_its_rule_holds():
    run, off, whole = rule_lenses(ALL_FOUR, FEATURE_RULES, surface=True, last_task=True, lines=301)
    assert run == ALL_FOUR and off == {} and whole == ["spec"]


def test_rule_lenses_counts_exactly_the_threshold_as_not_over_it():
    assert "maintainability" not in rule_lenses(ALL_FOUR, FEATURE_RULES, lines=300)[0]


def test_rule_lenses_needs_the_line_count_for_a_code_lines_rule():
    with pytest.raises(ValueError, match="start"):
        rule_lenses(ALL_FOUR, FEATURE_RULES)


def test_combine_lists_the_lenses_kept_off_the_task(tmp_path):
    write_review(tmp_path, "T1", 1, "correctness", PASS)
    result = combine(tmp_path, "T1", 1, ["correctness"], "abc", not_run={"security": "surface: none"})
    assert result.verdict == "PASS" and result.not_run == {"security": "surface: none"}
    assert "## Not run on this task\n- security: surface: none\n" in render_panel_summary(result)


def commit_file(repo: Path, rel: str, text: str) -> str:
    path = repo / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")
    git(repo, "add", "--", rel)
    git(repo, "commit", "-q", "-m", f"change {rel}")
    return git(repo, "rev-parse", "HEAD")


def lines(count: int) -> str:
    return "".join(f"line {n}\n" for n in range(count))


def test_code_lines_leaves_out_tests_documents_and_left_out_globs(git_repo):
    start = git(git_repo, "rev-parse", "HEAD")
    commit_file(git_repo, "src/app.py", lines(40))
    commit_file(git_repo, "tests/test_app.py", lines(100))
    commit_file(git_repo, "docs/guide.md", lines(100))
    commit_file(git_repo, "gen/api.py", lines(100))
    commit_file(git_repo, "web/app.test.ts", lines(100))
    assert code_lines(git_repo, start, "HEAD", ["gen/*"]) == 40
    assert code_lines(git_repo, start, "HEAD") == 140


WHEN_REVIEW_MD = REVIEW_MD.replace(
    "  feature: [correctness, security, maintainability]\n",
    "  feature: [correctness, security, maintainability, spec]\n",
).replace(
    "nit_cap: %d\n",
    "when:\n  feature: {security: surface, maintainability: code-lines>5, spec: last-task}\nnit_cap: %d\n",
)


def make_git_project(tmp_path: Path) -> tuple[Path, str]:
    """A git project with a Feature work folder and the when rules above; returns the folder and the start commit."""
    root = tmp_path / "proj"
    work = root / "sw-factory" / "work" / "FEA-1-demo"
    work.mkdir(parents=True)
    (root / "sw-factory.yaml").write_text(
        "project: demo\napprovers: [owner]\nverify: {quick: q, full: f}\n", encoding="utf-8")
    (root / "REVIEW.md").write_text(WHEN_REVIEW_MD % 5, encoding="utf-8")
    git(root, "init", "-q")
    git(root, "config", "user.email", "t@example.com")
    git(root, "config", "user.name", "T")
    git(root, "add", "-A")
    git(root, "commit", "-q", "-m", "start")
    return work, git(root, "rev-parse", "HEAD")


def run_lenses(work: Path, *extra: str, rnd: str = "1") -> int:
    return cli.main(["panel", "lenses", str(work), "--task", "T1", "--round", rnd, *extra])


def test_cli_panel_lenses_applies_the_when_rules(tmp_path, capsys):
    work, start = make_git_project(tmp_path)
    commit_file(work.parents[2], "src/app.py", lines(3))
    assert run_lenses(work, "--start", start) == 0
    assert capsys.readouterr().out == (
        "correctness\n"
        "# not run: security (surface: the task touches no security surface)\n"
        "# not run: maintainability (code-lines>5: the change has 3 lines of code)\n"
        "# not run: spec (last-task: it reviews the item's (or milestone's) last task)\n"
    )


def test_cli_panel_lenses_on_the_last_task_of_a_surface_change(tmp_path, capsys):
    work, start = make_git_project(tmp_path)
    commit_file(work.parents[2], "src/app.py", lines(9))
    assert run_lenses(work, "--start", start, "--surface", "--last-task") == 0
    assert capsys.readouterr().out == (
        "correctness\nsecurity\nmaintainability\nspec\n"
        "# whole change: spec (from the start of the item, or of the Epic milestone)\n"
    )


def test_cli_panel_lenses_needs_the_start_for_a_code_lines_rule(tmp_path, capsys):
    work, _ = make_git_project(tmp_path)
    assert run_lenses(work) == 2 and "--start" in capsys.readouterr().err


def test_cli_panel_combine_uses_the_same_rules(tmp_path, capsys):
    work, start = make_git_project(tmp_path)
    commit_file(work.parents[2], "src/app.py", lines(3))
    write_review(work, "T1", 1, "correctness", PASS)
    assert run_panel(work, "--start", start) == 0  # the other three are not missing
    out = capsys.readouterr().out
    assert "## Not run on this task" in out and "## Missing\nNone." in out


def test_cli_panel_combine_with_surface_needs_the_security_review(tmp_path, capsys):
    work, start = make_git_project(tmp_path)
    write_review(work, "T1", 1, "correctness", PASS)
    assert run_panel(work, "--start", start, "--surface") == 2
    assert "## Missing\n- security" in capsys.readouterr().out


# --------------------------------------------------------------------------- the reviewed commit after the last round (F24)

def write_summary(work: Path, task: str, rnd: int, verdict: str, commit: str) -> None:
    path = panel_path(work, task, rnd)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"VERDICT: {verdict}\nCommit: {commit}\n", encoding="utf-8")


def test_latest_reviewed_commit_takes_a_pass(tmp_path):
    write_summary(tmp_path, "T1", 1, "PASS", "aaa")
    assert latest_reviewed_commit(tmp_path, 5) == "aaa"


def test_latest_reviewed_commit_takes_changes_in_the_last_round_with_its_disposition(tmp_path):
    write_summary(tmp_path, "T1", 1, "PASS", "aaa")
    write_summary(tmp_path, "T2", 5, "CHANGES", "bbb")
    assert latest_reviewed_commit(tmp_path, 5) == "aaa"  # no disposition yet: the round is not closed
    (tmp_path / "reviews" / "disposition-T2-r5.md").write_text("# Disposition\n", encoding="utf-8")
    assert latest_reviewed_commit(tmp_path, 5) == "bbb"
    assert latest_reviewed_commit(tmp_path, 6) == "aaa"  # round 5 is not the last of six


def test_latest_reviewed_commit_ignores_earlier_changes_and_incomplete_rounds(tmp_path):
    write_summary(tmp_path, "T1", 2, "CHANGES", "aaa")
    (tmp_path / "reviews" / "disposition-T1-r2.md").write_text("x\n", encoding="utf-8")
    write_summary(tmp_path, "T1", 3, "INCOMPLETE", "bbb")
    assert latest_reviewed_commit(tmp_path, 3) is None


def test_latest_reviewed_commit_prefers_a_later_round_of_the_same_task(tmp_path):
    write_summary(tmp_path, "T1", 5, "CHANGES", "aaa")
    (tmp_path / "reviews" / "disposition-T1-r5.md").write_text("x\n", encoding="utf-8")
    write_summary(tmp_path, "T1", 6, "PASS", "bbb")  # the confirmation round of a tester-FAIL fix
    assert latest_reviewed_commit(tmp_path, 5) == "bbb"


# --------------------------------------------------------------------------- targets in the beside layout

def test_parse_target_commits():
    assert parse_target_commits("ui@a1, plugins/radio@b2") == {"ui": "a1", "plugins/radio": "b2"}
    assert parse_target_commits(".@c3") == {".": "c3"}


@pytest.mark.parametrize("value", ["abc123", "ui@a1, b2", "@a1", "ui@"])
def test_parse_target_commits_refuses_a_value_that_is_not_one_per_target(value):
    with pytest.raises(ValueError, match="<path>@<sha>"):
        parse_target_commits(value)


def beside_review(beside_project, review_md: str = REVIEW_MD) -> Path:
    (beside_project.records / "REVIEW.md").write_text(review_md % 5 if "%d" in review_md else review_md, encoding="utf-8")
    work = beside_project.item.path
    for lens in ("correctness", "security", "maintainability", "spec"):
        write_review(work, "T1", 1, lens, PASS)
    return work


def test_combine_beside_records_each_target_head(beside_project, capsys):
    work = beside_review(beside_project)
    cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"])
    assert "VERDICT: PASS" in capsys.readouterr().out
    expected = f".@{git(beside_project.product, 'rev-parse', 'HEAD')}, plugins/radio@{git(beside_project.radio, 'rev-parse', 'HEAD')}"
    summary = panel_path(work, "T1", 1).read_text(encoding="utf-8").splitlines()
    assert summary[1] == f"Commit: {expected}"


def test_combine_beside_keeps_an_explicit_commit(beside_project, capsys):
    work = beside_review(beside_project)
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1", "--commit", ".@a1, plugins/radio@b2"]) == 0
    assert panel_path(work, "T1", 1).read_text(encoding="utf-8").splitlines()[1] == "Commit: .@a1, plugins/radio@b2"


def test_code_lines_beside_sums_targets(beside_project, capsys):
    work = beside_review(beside_project, WHEN_REVIEW_MD.replace("code-lines>5", "code-lines>15"))
    assert cli.main(["panel", "lenses", str(work), "--task", "T1", "--round", "1"]) == 0
    assert "# not run: maintainability" not in capsys.readouterr().out  # 10 + 10 = 20 > 15


def test_code_lines_beside_one_target_alone_is_not_enough(beside_project, capsys):
    work = beside_review(beside_project, WHEN_REVIEW_MD.replace("code-lines>5", "code-lines>25"))
    assert cli.main(["panel", "lenses", str(work), "--task", "T1", "--round", "1"]) == 0
    assert "# not run: maintainability (code-lines>25: the change has 20 lines of code)" in capsys.readouterr().out
