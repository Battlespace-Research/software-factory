"""Grant a checkpoint only for the current document, revision, and complete saved panel."""
import pytest

from types import SimpleNamespace

from swfactory.assignments import acceptance_text, latest
from swfactory.document_panel import document_identity, document_panel, document_roles, require_document as check_document
from swfactory.roster import save
from test_roster import CHANGES, PASS, freeze_round, vote

B = "doc-reviewer-b"
A = "doc-reviewer-a"


def require_document(work, artifact, revision, rounds, *, decision=None):
    return check_document(work, latest(work, artifact), revision,
                          SimpleNamespace(max_rounds=rounds, approvers=["Alice"]), decision=decision)


def _document(work, *, artifact="spec", revision="1", mode="all"):
    work.mkdir()
    doc = work / f"{artifact}.md"
    doc.write_text(f"# Title\n\nStatus: rev {revision} · not approved\n\nBody\n", encoding="utf-8")
    identity = document_identity(work, artifact, revision)
    roles = document_roles(work)
    row = freeze_round(work, roles=roles, mode=mode, identity=identity, artifact=artifact, revision=revision)
    return row, doc


def test_document_approval_rejects_stale_panel(tmp_path):
    work = tmp_path / "FEA-1-example"
    row, doc = _document(work)
    assert document_roles(work) == [B]
    vote(work, row, B)
    path = vote(work, row, B, "second")
    assert path.name == "spec-r1-doc-reviewer-b--second.md"
    _, result, text = document_panel(work, "spec", "1", 1)
    assert result.verdict == "PASS" and row["digest"] in text and "Commit:" not in text
    with pytest.raises(ValueError):
        require_document(work, "spec", "1", 5)
    saved = save(work, row, text)
    doc.write_text("# Title\n\nStatus: rev 1 · approved\n\nBody\n", encoding="utf-8")
    assert require_document(work, "spec", "1", 5).exception is None
    with pytest.raises(ValueError):
        require_document(work, "spec", "2", 5)
    saved.write_text(text + "tampered", encoding="utf-8")
    with pytest.raises(ValueError):
        require_document(work, "spec", "1", 5)
    save(work, row, text)
    doc.write_text("# Title\n\nStatus: rev 1 · approved\n\nChanged\n", encoding="utf-8")
    with pytest.raises(ValueError):
        require_document(work, "spec", "1", 5)


@pytest.mark.parametrize(("data", "expected"), [(None, "INCOMPLETE"), (b"?", "INCOMPLETE"),
                                               (CHANGES, "CHANGES"), (PASS, "PASS")])
def test_document_peer_outcomes_and_exception(tmp_path, data, expected):
    work = tmp_path / "FEA-1"
    row, _ = _document(work, artifact="plan")
    vote(work, row, B)
    if data:
        vote(work, row, B, "second", data)
    _, result, text = document_panel(work, "plan", "1", 1)
    assert result.verdict == expected
    save(work, row, text)
    if expected == "PASS":
        assert require_document(work, "plan", "1", 5).exception is None
        vote(work, row, B, "second")
        with pytest.raises(ValueError):
            require_document(work, "plan", "1", 5)
        return
    (work / "decisions.md").write_text(f"| D1 | date | Alice: {acceptance_text(work, row)} | later | |")
    with pytest.raises(ValueError):
        require_document(work, "plan", "1", 1, decision="D1")
    (work / "reviews/disposition-plan-r1.md").write_text("R1 declined with a reason", encoding="utf-8")
    with pytest.raises(ValueError):
        require_document(work, "plan", "1", 1)
    with pytest.raises(ValueError):
        require_document(work, "plan", "1", 5, decision="D1")
    if expected == "INCOMPLETE":
        with pytest.raises(ValueError):
            require_document(work, "plan", "1", 1, decision="D1")
    else:
        assert require_document(work, "plan", "1", 1, decision="D1").exception.decision == "D1"


@pytest.mark.parametrize("missing", [A, B])
def test_epic_needs_both_roles(tmp_path, missing):
    work = tmp_path / "EPIC-7"
    row, _ = _document(work, mode=None)
    assert document_roles(work) == [A, B]
    vote(work, row, B if missing == A else A)
    assert document_panel(work, "spec", "1", 1)[1].verdict == "INCOMPLETE"


def test_status_exclusion_is_header_only(tmp_path):
    doc = tmp_path / "plan.md"
    doc.write_text("Status: rev 2 · reviewing\nBody\nStatus: private\n", encoding="utf-8")
    before = document_identity(tmp_path, "plan", "2")
    doc.write_text("Status: rev 2 · approved\nBody\nStatus: public\n", encoding="utf-8")
    assert document_identity(tmp_path, "plan", "2") != before
    with pytest.raises(ValueError):
        document_identity(tmp_path, "plan", "1")
