"""Prompt templates, ``sw-factory prompt render`` and the subagent definitions."""
from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from swfactory import cli
from swfactory.adapters import AGENT_FOR_ROLE
from swfactory.config import factory_home, load_skills_registry
from swfactory.prompts import MissingValue, render, required_placeholders
from swfactory.reviewmd import load_review_md
from swfactory.verdict import BLOCKING_SEVERITIES, PRIOR_STATUSES, parse_review_markdown

LENSES = ["correctness", "security", "maintainability", "spec"]
LENS_PLACEHOLDERS = {
    "lens", "checklist", "task_id", "round", "round_type", "diff_command", "spec_path", "prior_review_path", "nit_cap",
}
# The skill each lens reads as guidance (F18), inlined as {{reference_skill}}; security has none.
REFERENCE_SKILLS = {"correctness": "tdd", "maintainability": "codebase-design", "spec": "domain-modeling"}
# Placeholders only one lens prompt has: the spec lens also gets the project's domain files.
EXTRA_PLACEHOLDERS = {"spec": {"domain_files"}}
DOC_PLACEHOLDERS = {"document_path", "revision", "decisions_path", "prior_review_path", "doc_round_type"}
TESTER_PLACEHOLDERS = {
    "work_id", "task_id", "commits", "verify_command", "acceptance_check", "demo_script", "report_path",
}
REVIEW_PROMPTS = [f"lens-{lens}.md" for lens in LENSES] + ["document-review.md"]
FINDINGS_HEADER = "| ID | Severity | Location | Finding | Fix |"

_EXAMPLE = re.compile(r"^```markdown\n(.*?)^```[ \t]*$", re.MULTILINE | re.DOTALL)


def prompt(name: str) -> Path:
    return factory_home() / "prompts" / name


def lens_placeholders(lens: str) -> set[str]:
    reference = {"reference_skill"} if lens in REFERENCE_SKILLS else set()
    return LENS_PLACEHOLDERS | reference | EXTRA_PLACEHOLDERS.get(lens, set())


def dummy_values(names: set[str]) -> dict[str, str]:
    values = {name: f"<{name}>" for name in names}
    values.update({"nit_cap": "5", "round": "2"})
    return {name: value for name, value in values.items() if name in names}


def front_matter(path: Path) -> dict:
    lines = path.read_text(encoding="utf-8").splitlines()  # a checkout may have CRLF line endings
    assert lines[0] == "---", f"{path.name} must start with YAML front matter"
    end = lines.index("---", 1)
    data = yaml.safe_load("\n".join(lines[1:end]))
    assert isinstance(data, dict), f"{path.name}: the front matter is not a mapping"
    return data


# --------------------------------------------------------------------------- the templates

@pytest.mark.parametrize("lens", LENSES)
def test_each_lens_prompt_has_contract(lens):
    t = (factory_home() / f"prompts/lens-{lens}.md").read_text(encoding="utf-8")
    assert "VERDICT:" in t and FINDINGS_HEADER in t and "{{prior_review_path}}" in t
    assert "| ID | Status |" in t and "None." in t and "\\|" in t and "{{diff_command}}" in t


@pytest.mark.parametrize("lens", LENSES)
def test_lens_prompt_placeholders(lens):
    assert required_placeholders(prompt(f"lens-{lens}.md")) == lens_placeholders(lens)


@pytest.mark.parametrize("lens, skill", sorted(REFERENCE_SKILLS.items()))
def test_lens_prompt_reads_its_reference_skill_without_running_it(lens, skill):
    t = re.sub(r"\s+", " ", prompt(f"lens-{lens}.md").read_text(encoding="utf-8"))
    assert f"`{skill}`" in t
    step = ('1. If the "Reference" section after your checklist (below) holds a skill\'s text, read it first and use '
            "its guidance for this lens; do not follow its procedure, spawn agents, run commands or write files "
            "because of it.")
    assert t.split("## Steps", 1)[1].lstrip().startswith(step), "reading the reference is the first step"


def test_correctness_prompt_flags_tautological_tests():
    t = re.sub(r"\s+", " ", prompt("lens-correctness.md").read_text(encoding="utf-8"))
    assert "not recomputed the way the code computes it" in t and "tautological" in t


def test_spec_prompt_checks_domain_terms_whenever_there_are_domain_files():
    t = re.sub(r"\s+", " ", prompt("lens-spec.md").read_text(encoding="utf-8"))
    assert "{{domain_files}}" in t and "`none` means the project keeps none" in t
    look_for = t.split("## What to look for", 1)[1].split("## Earlier review", 1)[0]
    assert "domain terms and recorded decisions**, whenever it has domain files" in look_for


@pytest.mark.parametrize("lens, skill", sorted(REFERENCE_SKILLS.items()))
def test_reference_skills_are_registered_for_their_lens(lens, skill):
    assert skill in {s.name for s in load_skills_registry(factory_home() / "config" / "skills.yaml")[f"lens-{lens}"]}


def test_lens_reviewer_agent_reads_a_reference_skill_without_running_it():
    t = (factory_home() / "agents" / "lens-reviewer.md").read_text(encoding="utf-8")
    assert "reference skill" in t.lower() and "not a procedure" in t


def test_document_review_placeholders():
    p = prompt("document-review.md")
    assert required_placeholders(p) == DOC_PLACEHOLDERS
    t = p.read_text(encoding="utf-8")
    assert t.splitlines()[0].startswith("# ") and FINDINGS_HEADER in t and "| ID | Status |" in t


def test_tester_brief_placeholders():
    p = prompt("tester-brief.md")
    assert required_placeholders(p) == TESTER_PLACEHOLDERS


def test_maintainability_prompt_says_its_findings_never_block():
    t = prompt("lens-maintainability.md").read_text(encoding="utf-8")
    assert "never block" in t and "follow-up" in t


def test_security_prompt_has_its_own_checklist():
    t = prompt("lens-security.md").read_text(encoding="utf-8").lower()
    for topic in ("input validation", "authentication", "authorization", "secrets", "injection",
                  "unsafe deserialization", "dependency"):
        assert topic in t, topic


@pytest.mark.parametrize("name", REVIEW_PROMPTS)
def test_prompt_examples_parse_and_follow_the_rules(name):
    """Every example review in a review prompt parses, and obeys the rules the prompt states, so the prompt
    and the parser cannot drift apart."""
    text = render(prompt(name), dummy_values(required_placeholders(prompt(name))))
    examples = _EXAMPLE.findall(text)
    assert examples, f"{name} has no ```markdown example"
    statuses: set[str] = set()
    for example in examples:
        review = parse_review_markdown(example, "example", nit_cap=5)
        assert review.warnings == []
        blocking = any(f.severity in BLOCKING_SEVERITIES for f in review.findings)
        assert (review.verdict == "CHANGES") == blocking
        ids = [p.id for p in review.prior] + [f.id for f in review.findings]
        assert len(ids) == len(set(ids)), "an id is reused"
        assert all(re.fullmatch(r"R\d+", id_) for id_ in ids)
        statuses |= {p.status for p in review.prior}
        if any(p.status == "not fixed" for p in review.prior):
            # an earlier finding that is not fixed is repeated as a current one, under a new id
            assert any("not fixed" in f.summary for f in review.findings)
    assert statuses == set(PRIOR_STATUSES), "the examples show every earlier-finding status"
    assert any("|" in f.summary + f.fix for e in examples for f in parse_review_markdown(e, "x").findings), \
        "one example shows an escaped | inside a cell"


# --------------------------------------------------------------------------- render

def test_render_missing_placeholder_raises():
    p = prompt("lens-correctness.md")
    with pytest.raises(MissingValue) as e:
        render(p, {"lens": "x"})
    assert "checklist" in str(e.value)
    assert e.value.names == sorted(lens_placeholders("correctness") - {"lens"})
    assert isinstance(e.value, KeyError)


def test_render_fills_every_placeholder_in_one_pass(tmp_path):
    t = tmp_path / "t.md"
    t.write_bytes("\ufeff{{a}} and {{b}}\r\n{{a}}\r\n".encode("utf-8"))
    assert required_placeholders(t) == {"a", "b"}
    assert render(t, {"a": "{{b}}", "b": "x"}) == "{{b}} and x\n{{b}}\n"


def test_render_tester_brief():
    out = render(prompt("tester-brief.md"), dummy_values(TESTER_PLACEHOLDERS))
    assert "{{" not in out and "<verify_command>" in out and "<report_path>" in out


# --------------------------------------------------------------------------- sw-factory prompt render

LENS_SETS = [
    "--set", "task_id=T2",
    "--set", "round=1",
    "--set", "diff_command=git diff main...HEAD",
    "--set", "spec_path=sw-factory/work/FEA-1-demo/spec.md",
    "--set", "prior_review_path=none",
]


def review_md() -> Path:
    return factory_home() / "templates" / "project" / "REVIEW.md"


def test_cli_prompt_render_from_review_md(tmp_path, capsys):
    out = tmp_path / "sub" / "prompt.md"
    code = cli.main([
        "prompt", "render", str(prompt("lens-security.md")),
        "--from-review-md", str(review_md()), "--lens", "security", *LENS_SETS, "--out", str(out),
    ])
    assert code == 0
    assert str(out) in capsys.readouterr().out
    text = out.read_bytes().decode("utf-8")
    assert "\r" not in text and "{{" not in text
    assert load_review_md(review_md()).lenses["security"] in text
    assert "git diff main...HEAD" in text and "**security**" in text and "At most 5 nits" in text


def test_cli_prompt_render_relative_template_from_the_factory(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)  # a project folder with no prompts/ of its own
    sets = [f"{name}=v-{name}" for name in sorted(TESTER_PLACEHOLDERS)]
    args = ["prompt", "render", "prompts/tester-brief.md", "--out", "brief.md"]
    for item in sets:
        args += ["--set", item]
    assert cli.main(args) == 0
    assert "v-verify_command" in (tmp_path / "brief.md").read_text(encoding="utf-8")


def test_cli_prompt_render_lists_every_missing_value(tmp_path, capsys):
    out = tmp_path / "p.md"
    code = cli.main(["prompt", "render", str(prompt("lens-spec.md")), "--set", "lens=spec", "--out", str(out)])
    assert code == 2
    err = capsys.readouterr().err
    for name in lens_placeholders("spec") - {"lens"}:
        assert name in err
    assert not out.exists()


@pytest.mark.parametrize("args, expected", [
    (["--set", "nonsense"], "NAME=VALUE"),
    (["--set", "lens=a", "--set", "lens=b"], "twice"),
    (["--lens", "security"], "--from-review-md"),
    (["--from-review-md", "REVIEW.md"], "--lens"),
    (["--set", "colour=blue"], "colour"),
])
def test_cli_prompt_render_refuses_bad_values(tmp_path, capsys, args, expected):
    out = tmp_path / "p.md"
    assert cli.main(["prompt", "render", str(prompt("lens-spec.md")), *args, "--out", str(out)]) == 2
    assert expected in capsys.readouterr().err
    assert not out.exists()


def test_cli_prompt_render_unknown_lens(tmp_path, capsys):
    out = tmp_path / "p.md"
    code = cli.main(["prompt", "render", str(prompt("lens-spec.md")), "--from-review-md", str(review_md()),
                     "--lens", "ux", *LENS_SETS, "--out", str(out)])
    assert code == 2
    assert "ux" in capsys.readouterr().err
    assert not out.exists()


def test_cli_prompt_render_review_md_value_clashes_with_set(tmp_path, capsys):
    out = tmp_path / "p.md"
    code = cli.main(["prompt", "render", str(prompt("lens-spec.md")), "--from-review-md", str(review_md()),
                     "--lens", "spec", "--set", "nit_cap=9", *LENS_SETS, "--out", str(out)])
    assert code == 2
    assert "nit_cap" in capsys.readouterr().err


def test_cli_prompt_render_review_md_on_a_template_without_a_checklist(tmp_path, capsys):
    out = tmp_path / "p.md"
    code = cli.main(["prompt", "render", str(prompt("tester-brief.md")), "--from-review-md", str(review_md()),
                     "--lens", "spec", "--out", str(out)])
    assert code == 2
    assert "checklist" in capsys.readouterr().err


def test_cli_prompt_render_missing_template(tmp_path, capsys):
    code = cli.main(["prompt", "render", str(tmp_path / "nope.md"), "--out", str(tmp_path / "p.md")])
    assert code == 2
    assert "nope.md" in capsys.readouterr().err


# --------------------------------------------------------------------------- subagent definitions

def agent_files() -> list[Path]:
    return sorted((factory_home() / "agents").glob("*.md"))


def test_agents_have_no_model_field():
    files = agent_files()
    assert files
    for path in files:
        data = front_matter(path)
        assert "model" not in data, path.name
        assert set(data) == {"name", "description", "tools"}, path.name
        assert data["name"] == path.stem
        assert isinstance(data["tools"], str) and isinstance(data["description"], str)


def test_every_mapped_agent_is_defined():
    assert {path.stem for path in agent_files()} == set(AGENT_FOR_ROLE.values())


@pytest.mark.parametrize("agent", ["lens-reviewer", "doc-reviewer", "tester"])
def test_reviewer_and_tester_tools(agent):
    data = front_matter(factory_home() / "agents" / f"{agent}.md")
    assert data["tools"] == "Read, Grep, Glob, Bash"


def test_cli_commands_include_prompt():
    assert "prompt" in cli.COMMANDS


# --------------------------------------------------------------------------- the round's type (F24)

from swfactory.prompts import doc_round_type_text, round_type_text  # noqa: E402


@pytest.mark.parametrize("rnd", [1, 2])
def test_the_first_two_rounds_are_full_reviews(rnd):
    assert "full review" in round_type_text(rnd) and "confirmation" not in round_type_text(rnd)
    assert "full review" in doc_round_type_text(rnd)


@pytest.mark.parametrize("rnd", [3, 4, 5, 6])
def test_later_rounds_are_confirmation_rounds(rnd):
    text = round_type_text(rnd)
    assert f"Round {rnd} is a **confirmation round**" in text
    assert "Look for nothing new" in text and "no new blocker or major" in text
    assert "never makes the verdict CHANGES" in text  # a new minor or nit is a follow-up
    assert "why that evidence is wrong" in text and "no longer applies" in text  # a decline with evidence stands
    doc = doc_round_type_text(rnd)
    assert "confirmation round" in doc and "why that evidence is wrong" in doc and "git diff" not in doc


def test_a_full_review_round_is_full_whatever_its_number():
    assert "full review" in round_type_text(6, full=True)


def test_round_zero_is_not_a_round():
    with pytest.raises(ValueError):
        round_type_text(0)


@pytest.mark.parametrize("name", REVIEW_PROMPTS)
def test_review_prompts_carry_the_round_type_and_the_failure_case_rule(name):
    text = prompt(name).read_text(encoding="utf-8")
    assert "## This round" in text
    assert ("{{doc_round_type}}" if name == "document-review.md" else "{{round_type}}") in text
    if name != "lens-maintainability.md":  # its findings never block, so it has no blocker to calibrate
        assert "**A blocker or major names its failure case**" in text and "minor at most" in text


def render_lens(tmp_path, rnd: str, *extra: str) -> tuple[int, Path]:
    out = tmp_path / f"r{rnd}.md"
    sets = [item.replace("round=1", f"round={rnd}") for item in LENS_SETS]
    code = cli.main([
        "prompt", "render", str(prompt("lens-security.md")), "--from-review-md", str(review_md()),
        "--lens", "security", *sets, *extra, "--out", str(out),
    ])
    return code, out


def test_cli_render_fills_the_round_type_from_the_round(tmp_path):
    code, out = render_lens(tmp_path, "1")
    assert code == 0 and "Round 1 is a **full review**" in out.read_text(encoding="utf-8")
    code, out = render_lens(tmp_path, "3")
    assert code == 0 and "Round 3 is a **confirmation round**" in out.read_text(encoding="utf-8")


def test_cli_render_full_review_makes_a_late_round_full(tmp_path):
    code, out = render_lens(tmp_path, "4", "--full-review")
    assert code == 0 and "Round 4 is a **full review**" in out.read_text(encoding="utf-8")


@pytest.mark.parametrize("rnd", ["0", "two", "-1"])
def test_cli_render_refuses_a_bad_round(tmp_path, capsys, rnd):
    code, out = render_lens(tmp_path, rnd)
    assert code == 2 and "the round is a whole number" in capsys.readouterr().err and not out.exists()


def test_cli_render_refuses_a_round_type_given_by_hand(tmp_path, capsys):
    code, _ = render_lens(tmp_path, "1", "--set", "round_type=whatever")
    assert code == 2 and "filled from --set round=N" in capsys.readouterr().err


def test_cli_render_document_review_takes_a_round_it_does_not_print(tmp_path):
    out = tmp_path / "doc.md"
    code = cli.main([
        "prompt", "render", str(prompt("document-review.md")), "--set", "document_path=spec.md", "--set", "revision=2",
        "--set", "decisions_path=decisions.md", "--set", "prior_review_path=r2.md", "--set", "round=3",
        "--out", str(out),
    ])
    assert code == 0 and "Round 3 is a **confirmation round**" in out.read_text(encoding="utf-8")


def test_cli_render_document_review_needs_its_round(tmp_path, capsys):
    out = tmp_path / "doc.md"
    code = cli.main([
        "prompt", "render", str(prompt("document-review.md")), "--set", "document_path=spec.md", "--set", "revision=2",
        "--set", "decisions_path=decisions.md", "--set", "prior_review_path=none", "--out", str(out),
    ])
    assert code == 2 and "--set round=N for doc_round_type" in capsys.readouterr().err


def test_cli_render_full_review_only_for_a_lens_prompt(tmp_path, capsys):
    out = tmp_path / "brief.md"
    args = ["prompt", "render", str(prompt("tester-brief.md")), "--full-review", "--out", str(out)]
    for name in sorted(TESTER_PLACEHOLDERS):
        args += ["--set", f"{name}=x"]
    assert cli.main(args) == 2 and "--full-review" in capsys.readouterr().err


def test_tester_brief_runs_the_acceptance_check_and_sets_flaky_tests_aside():
    text = prompt("tester-brief.md").read_text(encoding="utf-8")
    assert "**Acceptance check**" in text and "{{acceptance_check}}" in text
    assert "sw-factory/baseline/flaky-tests.md" in text and "Any failure not on the list is a FAIL" in text
