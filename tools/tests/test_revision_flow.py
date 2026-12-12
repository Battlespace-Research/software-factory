"""Public document revision rules exercised through the factory commands."""
import hashlib
from types import SimpleNamespace
from pathlib import Path

import pytest

from swfactory import cli
from swfactory.approvals import latest_approval
from swfactory.assignments import latest
from swfactory.document_panel import document_identity, document_panel
from swfactory.roster import begin_attempt
from test_roster import freeze_round, vote
from test_cli_roster import SHA, approve, document, review


def freeze(work, doc, rev):
    return cli.main(["role", "freeze", "--item", "FEA-9", "--artifact", doc, "--round", "1",
                     "--host", "openai", "--author", "openai", "--revision", rev, "--project", str(work)])


def test_header_required(review, capsys):
    work, _, _ = review
    (work / "spec.md").write_text("# Title\n\n\nStatus: rev 1\nBody")
    assert freeze(work, "spec", "5") != 0
    assert "Status: rev 5" in capsys.readouterr().err
    assert not latest(work, "spec")


@pytest.mark.parametrize("doc", ["spec", "plan"])
@pytest.mark.parametrize("title", ["", "# Title\n", "# Title\n\n"])
@pytest.mark.parametrize("rev", [2, "2.1", "2.10"])
def test_revision_labels(review, doc, title, rev):
    work, _, _ = review
    path = work / f"{doc}.md"
    path.write_bytes(f"{title}Status: rev {rev}\nBody\n".encode())
    assert freeze(work, doc, str(rev)) == 0
    row = latest(work, doc)
    assert row["revision"] == rev
    assert row["identity"] == hashlib.sha256(f"{title}Body\n".encode()).hexdigest()
    for sep in ("\r\n", "\r", "\n"):
        path.write_bytes(f"\ufeff{title}Status: rev {rev} approved\nBody\n".replace("\n", sep).encode())
        assert document_identity(work, doc, str(rev)) == row["identity"]
    vote(work, row, "doc-reviewer-b")
    vote(work, row, "doc-reviewer-b", "second")
    assert cli.main(["panel", "combine", str(work), "--document", doc, "--revision", str(rev), "--round", "1"]) == 0
    assert cli.main(["approve", "FEA-9", doc, "--rev", str(rev), "--quote", "OK", "--commit", SHA,
                     "--approver", "Alice", "--project", str(work)]) == 0
    assert latest_approval(work, doc).rev == str(rev)


@pytest.mark.parametrize("bad", ["", "0", "01", "2.0", "2.01", "2.1.1", "２", "2x", "1.", " 2"])
def test_invalid_revision(review, bad):
    work, _, _ = review
    (work / "plan.md").write_text(f"Status: rev {bad}\nBody", encoding="utf-8")
    assert freeze(work, "plan", bad) != 0
    assert not latest(work, "plan")


@pytest.mark.parametrize("header", ["", "Status: rev 2", "Status: rev 1.0", "# Title\n \nStatus: rev 1",
                                    "meta\nStatus: rev 1", "Status: rev 1x"])
def test_malformed_header(review, header):
    work, _, _ = review
    (work / "spec.md").write_text(header + "\nBody")
    assert freeze(work, "spec", "1") != 0
    assert latest(work, "spec") is None


def test_legacy_and_revision_order(review):
    work, _, _ = review
    (work.parents[2] / "sw-factory.yaml").write_text("project: Demo\napprovers: [Alice]\n")
    for rev in ("2", "2.10", "2.1", "1.1.1"):
        assert cli.main(["approve", "FEA-9", "spec", "--rev", rev, "--quote", "OK", "--commit", SHA,
                         "--approver", "Alice", "--project", str(work)]) == 0
    assert latest_approval(work, "spec").rev == "2.10"
    assert document(work) != 0


def test_stale_document_peer(review, capsys):
    work, invoke, _ = review
    (work / "spec.md").write_text("Status: rev 1\nBody")
    assert invoke("spec") == invoke("spec", "second") == 0
    assert document(work) == 0
    capsys.readouterr()
    peer = work / "reviews/spec-r1-doc-reviewer-b--second.md"
    stale = peer.read_bytes()
    begin_attempt(work, latest(work, "spec"), "doc-reviewer-b", "second")
    peer.write_bytes(stale)
    assert document(work) == 2
    assert "INCOMPLETE" in capsys.readouterr().out
    assert approve(work) != 0


def test_revision_options(review, capsys):
    work, invoke, calls = review
    (work / "spec.md").write_text("Status: rev 2\nBody")
    assert freeze(work, "spec", "2") == 0
    assert invoke("spec") != 0 and not calls
    assert "revision differs" in capsys.readouterr().err
    panel = ["panel", "combine", str(work), "--round", "1"]
    for options in [["--document", "spec"], ["--document", "spec", "--revision", "2", "--commit", SHA],
                    ["--task", "T1", "--revision", "2"], ["--task", "spec"], ["--task", "plan"]]:
        assert cli.main(panel + options) != 0
        assert "revision" in capsys.readouterr().err
    with pytest.raises(SystemExit) as err:
        cli.main(panel + ["--task", "T1", "--document", "spec"])
    assert err.value.code == 2


def test_document_changed_during_review(review, monkeypatch):
    work, invoke, calls = review
    doc = work / "spec.md"
    doc.write_text("Status: rev 1\nBody")
    assert freeze(work, "spec", "1") == 0
    doc.write_text("Status: rev 2\nBody")
    assert invoke("spec") != 0 and not calls
    doc.write_text("Status: rev 1\nBody")
    output = work / "reviews/spec-r1-doc-reviewer-b.md"

    def change(inv, role, text, stage, **kwargs):
        stage.write_text("VERDICT: PASS")
        doc.write_text("Status: rev 1\nChanged")
        return SimpleNamespace(ok=True, observation=None, out_path=stage)

    prompt = work.parents[3] / "review-brief"
    prompt.write_text("Review draft")
    monkeypatch.setattr(cli, "run_invocation", change)
    assert cli.main(["role", "run", "doc-reviewer-b", "--host", "openai", "--item", "FEA-9",
                     "--artifact", "spec", "--round", "1", "--out", str(output),
                     "--prompt", str(prompt), "--project", str(work)]) != 0
    assert doc.read_text().endswith("Changed") and not output.exists()
    doc.write_text("Status: rev 1\nBody")
    assert invoke("spec") == invoke("spec", "second") == 0
    doc.write_text("Body")
    assert document(work) != 0
    doc.write_text("Status: rev 1\nBody")
    assert document(work) == 0
    doc.write_text("Status: rev 1\nChanged")
    assert approve(work) != 0 and not (work / "approvals").exists()


def test_older_bom_digest_needs_fresh_round(tmp_path):
    text = "\ufeffStatus: rev 1\nBody"
    work = tmp_path / "FEA-9-example"
    work.mkdir()
    (work / "spec.md").write_bytes(text.encode())
    freeze_round(work, roles=("doc-reviewer-b",), artifact="spec", revision=1,
                 identity=hashlib.sha256(text.encode()).hexdigest())
    with pytest.raises(ValueError, match="fresh round"):
        document_panel(work, "spec", "1", 1)


def test_revision_guidance(capsys):
    for command in ("role freeze", "role run", "panel combine", "approve"):
        with pytest.raises(SystemExit) as done:
            cli.main(command.split() + ["--help"])
        assert done.value.code == 0
        assert "2.10" in capsys.readouterr().out
    root = Path(__file__).resolve().parents[2]
    for rel in ("docs/guide/reference.md", "skills/orchestrate/SKILL.md"):
        text = (root / rel).read_text(encoding="utf-8")
        assert "Status: rev 2.10" in text and "leading zeros" in text
    rules = (root / "skills/orchestrate/references/checkpoints.md").read_text(encoding="utf-8")
    assert "fresh review round" in rules and "no new approval" in rules
