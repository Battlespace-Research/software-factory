"""CLI opt-in review exercises. No vendor executable is launched."""
import json
from types import SimpleNamespace

import pytest

from swfactory import cli, session_cli
from swfactory.assignments import code_identity, latest


SHA = "a" * 40


@pytest.fixture
def review(tmp_path, monkeypatch):
    monkeypatch.delenv("FACTORY_HOME", raising=False)
    work = tmp_path / "sw-factory/work/FEA-9-demo"
    work.mkdir(parents=True)
    (tmp_path / "sw-factory.yaml").write_text("""project: Test
approvers: [Alice]
orchestration:
  profiles:
    codex:
      reviewers:
        lens-correctness: &extra
          - {id: second, provider: openai, model: extra-reviewer, effort: high, rounds: all}
        doc-reviewer-b: *extra
""")
    (tmp_path / "REVIEW.md").write_text("""---
lenses: [correctness]
tracks:
  fix: [correctness]
  feature: [correctness]
  epic: [correctness]
---
## Lens: correctness
- Verify observed behavior.
""")
    prompt = tmp_path / "prompt"
    prompt.write_text("Check behavior")
    monkeypatch.setattr(cli, "_reviewed_commit", lambda work: SHA)
    monkeypatch.setattr(session_cli, "code_identity", lambda *args, **kwargs: cli._reviewed_commit(work))
    calls = []

    def invoke(artifact="T1", reviewer="primary", vote="PASS"):
        role = "lens-correctness" if artifact == "T1" else "doc-reviewer-b"
        label = role.removeprefix("lens-")
        suffix = "" if reviewer == "primary" else f"--{reviewer}"
        output = work / f"reviews/{artifact}-r1-{label}{suffix}.md"

        def fake(inv, resolved, text, stage, **kwargs):
            assert not stage.is_relative_to(work)
            calls.append(resolved.model)
            stage.write_text(f"VERDICT: {vote}")
            return SimpleNamespace(ok=True, out_path=stage)

        monkeypatch.setattr(cli, "run_invocation", fake)
        return cli.main(["role", "run", role, "--host", "openai", "--item", "FEA-9",
                         "--author", "openai", "--artifact", artifact, "--round", "1",
                         "--reviewer", reviewer, "--out", str(output), "--prompt", str(prompt),
                         "--project", str(tmp_path)])

    return work, invoke, calls


def test_primary_pass_cannot_hide_peer_changes(review, capsys):
    work, invoke, calls = review
    freeze = ["role", "freeze", "--item", "FEA-9", "--artifact", "T1", "--round", "1",
              "--host", "openai", "--author", "openai", "--project", str(work)]
    assert cli.main(freeze) == 0
    assert json.loads(capsys.readouterr().out)["artifact"] == "T1"
    assert latest(work, "T1")["identity"] == SHA
    combine = ["panel", "combine", str(work), "--task", "T1", "--round", "1"]
    assert invoke() == 0
    assert cli.main(combine) == 2
    assert "INCOMPLETE" in capsys.readouterr().out
    assert invoke("T1", "second", "CHANGES") == 0
    assert cli.main(combine) == 1
    assert "CHANGES" in capsys.readouterr().out
    assert calls[1] == "extra-reviewer" and calls[0] != calls[1]
    assert invoke("T1", "second") == 0
    assert cli.main(combine) == 0
    assert any((work / "assignments/T1/reports/archive").rglob("*.md"))
    assert cli.main(combine + ["--commit", "b" * 40]) == 2


def test_automatic_freeze_and_changed_policy(review):
    work, invoke, calls = review
    assert invoke() == 0
    cfg = work.parents[2] / "sw-factory.yaml"
    cfg.write_text(cfg.read_text().replace("extra-reviewer", "updated-reviewer"))
    assert invoke("T1", "second") == 0
    assert calls[-1] == "extra-reviewer"
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 0
    cfg.write_text(cfg.read_text().replace("orchestration:\n", "orchestration:\n  verification: report\n"))
    assert invoke("T1", "second") != 0
    assert len(calls) == 2
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 2


def test_explicit_commit_does_not_override_changed_target(review, monkeypatch):
    work, invoke, _ = review
    assert invoke() == invoke("T1", "second") == 0
    monkeypatch.setattr(cli, "_reviewed_commit", lambda work: "b" * 40)
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1", "--commit", SHA]) == 2
    assert not (work / "reviews/T1-r1-panel.md").exists()


def test_compare_complete_maps():
    from swfactory.assignments import same_revision

    assert same_revision("a@1, b@2", "b@2,a@1")
    assert not same_revision("a@1, b@2", "b@2,a@1,a@1")
    assert not same_revision("a@1, b@2", "b@3,a@1")

