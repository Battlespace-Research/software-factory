"""Exercise the read-only findings view with the same raw reports as the panel."""
import json
import shutil

import pytest

from swfactory import cli
from swfactory.config import factory_home


def project(root, beside=False):
    records = root / ".sw-factory" if beside else root
    records.mkdir(parents=True, exist_ok=True)
    layout = "beside" if beside else "in-repo"
    (records / "sw-factory.yaml").write_text(f"version: 1\nproject: demo\nlayout: {layout}\n", encoding="utf-8")
    shutil.copyfile(factory_home() / "templates/project/REVIEW.md", records / "REVIEW.md")
    return records


def test_advisory_blocker_visible(tmp_path, capsys):
    records = project(tmp_path)
    report = records / "a=b.md"
    report.write_text(
        "VERDICT: CHANGES\n## Findings\n| ID | Severity | Location | Finding | Fix |\n"
        "| A1 | blocker | module.py:4 | Broken loop | Bound it |\n", encoding="utf-8"
    )
    (records / "T1-r1-panel.md").write_text("VERDICT: PASS\n", encoding="utf-8")
    before = {p: p.read_bytes() for p in records.iterdir()}
    assert cli.main(["efficiency", "findings", f"maintainability={report}", "--project", str(records)]) == 0
    result = json.loads(capsys.readouterr().out)
    group, = result["blocking"]
    assert group["authority"] == "advisory"
    assert group["sources"] == [{
        "lens": "maintainability", "file": str(report), "verdict": "CHANGES", "authority": "advisory",
        "id": "A1", "severity": "blocker", "location": "module.py:4", "summary": "Broken loop", "fix": "Bound it",
    }]
    assert {p: p.read_bytes() for p in records.iterdir()} == before


@pytest.mark.parametrize("beside", [False, True])
@pytest.mark.parametrize("discover", [False, True])
def test_priorities_and_reviews(tmp_path, capsys, monkeypatch, beside, discover):
    root = tmp_path / "project"
    records = project(root, beside)
    args = [] if discover else ["--project", str(records / "sw-factory.yaml")]
    monkeypatch.chdir(root if discover else tmp_path)
    advisory = records / "maintainability.json"
    binding = records / "correctness.json"
    empty = records / "spec.md"
    advisory.write_text(json.dumps({"verdict": "CHANGES", "findings": [
        {"id": "A", "severity": "major", "summary": "Rename"},
    ]}), encoding="utf-8")
    binding.write_text(json.dumps({"verdict": "CHANGES", "findings": [
        {"id": "B", "severity": "minor", "summary": "Rename"},
        {"id": "C", "severity": "nit", "summary": "Typo"},
        {"id": "D", "severity": "major", "summary": "Missing path"},
        {"id": "E", "severity": "blocker", "summary": "Failed check"},
    ]}), encoding="utf-8")
    empty.write_text("VERDICT: CHANGES\n", encoding="utf-8")
    assert cli.main(["efficiency", "findings", f"maintainability={advisory}", f"correctness={binding}",
                     f"spec={empty}", *args]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [r["sources"][0]["id"] for r in result["blocking"]] == ["D", "E"]
    assert [r["sources"][0]["id"] for r in result["recommended"]] == ["A", "B"]
    assert [r["sources"][0]["id"] for r in result["informational"]] == ["C"]
    assert len(result["reviews"]) == 3
    assert result["reviews"][-1] == {
        "lens": "spec", "file": str(empty), "verdict": "CHANGES", "authority": "binding",
    }


@pytest.mark.parametrize("severity,fix,verdict,disagreement,authority", [
    ("minor", "make   bounded", "PASS", False, "binding"),
    ("minor", "make bounded", "CHANGES", True, "binding"),
    ("minor", "replace loop", "PASS", True, "binding"),
    ("major", "make bounded", "PASS", True, "binding"),
    ("blocker", "make bounded", "PASS", True, "advisory"),
])
def test_group_duplicates_with_all_evidence(tmp_path, capsys, severity, fix, verdict, disagreement, authority):
    records = project(tmp_path)
    first = records / "a.json"
    second = records / "b.json"
    original = {"id": "R1", "location": "src/a.py line 1", "severity": "minor",
                "summary": "break loop", "fix": "make bounded"}
    near = dict(original, id="R2", summary="Break loop")
    duplicate = dict(original, id="R3", location="src/a.py  line 1", summary="break   loop", severity=severity, fix=fix)
    first.write_text(json.dumps({"verdict": "PASS", "findings": [original, near]}), encoding="utf-8")
    second.write_text(json.dumps({"verdict": verdict, "findings": [duplicate]}), encoding="utf-8")
    lens = "maintainability" if authority == "advisory" else "spec"
    assert cli.main(["efficiency", "findings", f"correctness={first}", f"{lens}={second}",
                     "--project", str(records)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert [r["verdict"] for r in result["reviews"]] == ["PASS", verdict]
    assert len(result["blocking"]) == int(severity != "minor")
    group, distinct = result["blocking"] + result["recommended"]
    assert group["disagreement"] is disagreement
    assert group["authority"] == authority
    assert group["sources"] == [
        {**original, "file": str(first), "lens": "correctness", "verdict": "PASS", "authority": "binding"},
        {**duplicate, "file": str(second), "lens": lens, "verdict": verdict, "authority": authority},
    ]
    assert distinct["summary"] == "Break loop"
    assert len(distinct["sources"]) == 1


@pytest.mark.parametrize("invalid,expected", [
    ("unlisted=pass.md", "unlisted"),
    ("correctness=missing.md", "missing.md"),
    ("correctness=broken.md", "broken.md"),
    ("correctness=", "LENS=FILE"),
    ("correctness", "LENS=FILE"),
    ("=pass.md", "LENS=FILE"),
])
def test_bad_input_emits_no_partial_result(tmp_path, capsys, monkeypatch, invalid, expected):
    records = project(tmp_path)
    monkeypatch.chdir(records)
    (records / "pass.md").write_text("VERDICT: PASS\n", encoding="utf-8")
    (records / "broken.md").write_text("This is not a review.", encoding="utf-8")
    assert cli.main(["efficiency", "findings", "spec=pass.md", invalid]) == 2
    output = capsys.readouterr()
    assert output.out == ""
    assert expected in output.err


def test_binding_major_and_advisory_blocker_share_one_group(tmp_path, capsys):
    records = project(tmp_path)
    advisory = records / "one.md"
    binding = records / "two.md"
    header = "VERDICT: CHANGES\n## Findings\n| ID | Severity | Location | Finding | Fix |\n"
    advisory.write_text(header + "| R1 | blocker | x | Lost change | Rewrite |\n", encoding="utf-8")
    binding.write_text(header + "| R1 | major | x | Lost change | Rewrite |\n", encoding="utf-8")
    assert cli.main(["efficiency", "findings", f"maintainability={advisory}", f"correctness={binding}",
                     "--project", str(records)]) == 0
    result = json.loads(capsys.readouterr().out)
    group, = result["blocking"]
    assert group["authority"] == "binding" and group["disagreement"]
    assert [s["authority"] for s in group["sources"]] == ["advisory", "binding"]
    assert not result["recommended"] and not result["informational"]


def test_advisory_matches_roster(tmp_path, capsys):
    from swfactory.roster import is_advisory
    records = project(tmp_path)
    review = records / "pass.md"
    review.write_text("VERDICT: PASS\n")
    lenses = ["maintainability", "spec", "correctness"]
    assert cli.main(["efficiency", "findings", "--project", str(records),
                     *(f"{lens}={review}" for lens in lenses)]) == 0
    for source in json.loads(capsys.readouterr().out)["reviews"]:
        assert (source["authority"] == "advisory") == is_advisory("lens-" + source["lens"])
