"""Optional peer integration with only the existing fake command executable."""
import json
import os

import pytest

from swfactory import adapters, cli
from test_cli_roster import review


@pytest.fixture
def peer(review, tmp_path_factory, fake_cli, monkeypatch):
    work, _, _ = review
    root = work.parents[2]
    config = root / "sw-factory.yaml"
    text = config.read_text().replace("provider: openai", "provider: gemini")
    config.write_text(text.replace("orchestration:\n", "orchestration:\n  verification: report\n"))
    monkeypatch.setenv("SW_FACTORY_SESSION", "lead")
    monkeypatch.setenv("SW_FACTORY_HOST", "codex")
    fake = fake_cli.bin_dir / ("codex.cmd" if os.name == "nt" else "codex")
    monkeypatch.setattr(adapters, "AGY_EXE", str(fake))
    monkeypatch.setattr(adapters, "_agy_version", lambda exe, cwd: "1.5.30")
    fake_cli.mode("pass")
    brief = tmp_path_factory.mktemp("external") / "brief.md"
    brief.write_text("Review this isolated sample only.")
    out = work / "reviews/T1-r1-correctness--second.md"

    def run(*extra, prompt=brief):
        return cli.main(["role", "run", "lens-correctness", "--host", "openai", "--author", "openai",
                         "--item", "FEA-9", "--artifact", "T1", "--round", "1", "--reviewer", "second",
                         "--prompt", str(prompt), "--out", str(out), "--project", str(root), *extra])

    return work, out, run


def test_optional_peer_is_explicit_and_unknown(peer, fake_cli):
    work, out, run = peer
    assert run() == 0 and "vendor=gemini" in out.read_text(encoding="utf-8")
    evidence = work / "assignments/T1/r1/lens-correctness--second/attempt-1.json"
    record = json.loads(evidence.read_bytes())
    assert record["provider"] == "gemini" and record["status"] == "unknown" and record["allowed"]
    assert len(fake_cli.calls()) == 1
    call = fake_cli.calls()[0]
    assert "--print" in call["argv"] and call["prompt"] == ""
    fake_cli.mode("fail7")
    assert run() == 1 and not out.exists()
    assert len(fake_cli.calls()) == 2
    assert cli.main(["panel", "combine", str(work), "--task", "T1", "--round", "1"]) == 2


def test_optional_peer_rejects_schema_fallback_and_managed_inputs(peer, fake_cli):
    work, out, run = peer
    assert run("--schema", "unused") != 0
    assert run("--fallback") != 0
    assert run(prompt=work.parents[2] / "prompt") != 0
    assert not out.exists() and not (work / "assignments").exists()
    assert not fake_cli.calls()
