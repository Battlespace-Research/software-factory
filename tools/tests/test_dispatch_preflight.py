"""First dispatch must reject invalid review requests before creating assignment or attempt files."""
import pytest

from swfactory import cli
from test_cli_roster import review


@pytest.mark.parametrize("side", ["wrong-output", "wrong-peer", "unknown-role", "missing-prompt", "other-vote"])
def test_invalid_first_request_has_no_side_effects(review, side, monkeypatch, tmp_path_factory):
    work, _, _ = review
    root = work.parents[2]
    member = "unexpected" if side == "wrong-peer" else "primary"
    role = "lens-unknown" if side == "unknown-role" else "lens-correctness"
    suffix = "" if member == "primary" else "--" + member
    name = f"T1-r1-{role.removeprefix('lens-')}{suffix}.md"
    output = root / "invalid" if side == "wrong-output" else work / "reviews" / name
    prompt = tmp_path_factory.mktemp("external") / "prompt"
    prompt.write_text("brief")
    if side == "other-vote":
        prompt = work / "reviews/T2-r1-correctness--second.md"
        prompt.parent.mkdir()
        prompt.write_text("another reviewer's response")
    if side == "missing-prompt":
        prompt = prompt.parent / "missing.md"
    monkeypatch.setattr(cli, "run_invocation", lambda *a, **k: pytest.fail("invalid dispatch reached adapter"))

    def snapshot():
        return {p.relative_to(root): p.read_bytes() if p.is_file() else None for p in root.rglob("*")}

    before = snapshot()
    assert cli.main(["role", "run", role, "--host", "openai", "--item", "FEA-9", "--artifact", "T1",
                     "--author", "openai", "--round", "1", "--reviewer", member, "--out", str(output),
                     "--prompt", str(prompt), "--project", str(work)]) != 0
    assert snapshot() == before


def test_observer_prompt_is_external_for_any_opted_project(review):
    work, _, _ = review
    root = work.parents[2]
    output = work / "reviews/misplaced.md"
    assert cli.main(["prompt", "render", str(root / "prompt"), "--out", str(output)]) == 1
    assert not output.exists()


def test_document_rejects_destination_before_freeze(review, monkeypatch):
    work, _, _ = review
    root = work.parents[2]
    (work / "spec.md").write_text("Status: rev 1\n\nDraft")
    monkeypatch.setattr(cli, "run_invocation", lambda *a, **k: pytest.fail("unexpected adapter invocation"))
    assert cli.main(["role", "run", "doc-reviewer-b", "--host", "openai", "--item", "FEA-9",
                     "--author", "openai", "--artifact", "spec", "--revision", "1", "--round", "1",
                     "--prompt", str(root / "prompt"), "--out", str(root / "invalid"),
                     "--project", str(root)]) == 1
    assert not (work / "assignments").exists() and not (root / "invalid").exists()
