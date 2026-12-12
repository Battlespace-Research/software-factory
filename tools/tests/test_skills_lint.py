"""Lint the factory's own skills (design sections 6.3 and 13).

A factory skill is a SKILL.md that a Claude Code or Codex session loads and follows, calling the ``sw-factory`` CLI
for every deterministic step. These checks keep the skills honest about what they call:

- front matter with ``name`` (the folder's name) and a ``description`` that says when to use the skill: only when
  the owner asks for the factory, never because a bug or an idea came up in a set-up project (spec 5.10);
- every skill opens with the same "Defaults, not rules" preamble (spec 5.1);
- every ``sw-factory …`` call names a real command, subcommand and option of the CLI;
- one ``Uses skills:`` line per skill, naming only third-party skills registered in ``config/skills.yaml``;
- every ``references/…`` file a skill points to exists, and the hard-stop reference lists every default id.

The teammate guides (``docs/guide/*.md``) and the README follow the same command rule: every ``sw-factory …`` call
they show is a real command line of the CLI.
"""
from __future__ import annotations

import argparse
import re
import shlex
from pathlib import Path

import pytest
import yaml

from swfactory.cli import COMMANDS, build_parser
from swfactory.config import DEFAULT_HARD_STOPS, factory_home, load_skills_registry

EXPECTED_SKILLS = {
    "setup-project",
    "intake",
    "orchestrate",
    "task-loop",
    "review-panel",
    "merge-gate",
}

_USES_SKILLS = re.compile(r"^Uses skills:(.*)$", re.MULTILINE)
_COMMAND = re.compile(r"`sw-factory ([a-z][a-z-]*)")
_CALL_SPAN = re.compile(r"`(sw-factory [^`\n]+)`")
_FENCE = re.compile(r"^(```|~~~)")
# ``references/x.md`` in the skill's own folder, or ``../<other skill>/references/x.md``.
_REFERENCE = re.compile(r"(?:\.\./[A-Za-z0-9_-]+/)?references/[A-Za-z0-9_.-]+\.md")
_NAME_TOKEN = re.compile(r"[a-z][a-z-]*")

# The first paragraph after every skill's title (spec 5.1): each rule in a skill is a default the owner can bend.
DEFAULTS_PREAMBLE = (
    "> **Defaults, not rules.** Everything in this skill is a default. Read the project's `TAILORING.md` first "
    "(it sits next to `sw-factory.yaml`); it and the owner's word in chat win over anything here. When the owner "
    "bends a step, do it, say so in one line and log it as a row of the item's `decisions.md`; if it looks worth "
    "repeating, ask once whether to keep it as the project's default. When you want to bend a step yourself, "
    "propose it in one line and keep to the default until the owner agrees."
)
# Triggers that would start a skill without the owner asking for the factory (spec 5.10).
UNASKED_TRIGGERS = ("brings a bug", "finds no sw-factory.yaml")


def skills_dir() -> Path:
    return factory_home() / "skills"


def skill_files() -> list[Path]:
    return sorted(skills_dir().glob("*/SKILL.md"))


def skill_markdown() -> list[Path]:
    """Every Markdown file of every skill: the SKILL.md files and their references."""
    return sorted(skills_dir().glob("*/**/*.md"))


GUIDES = ("install.md", "using-the-factory.md")


def guide_markdown() -> list[Path]:
    """The teammate guides and the README: the documents that show ``sw-factory`` commands to people."""
    return sorted((factory_home() / "docs" / "guide").glob("*.md")) + [factory_home() / "README.md"]


def skill_names() -> set[str]:
    return {path.parent.name for path in skill_files()}


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")


def front_matter(path: Path) -> dict:
    lines = read(path).split("\n")
    assert lines[0] == "---", f"{path}: must start with YAML front matter"
    end = lines.index("---", 1)
    data = yaml.safe_load("\n".join(lines[1:end]))
    assert isinstance(data, dict), f"{path}: the front matter is not a mapping"
    return data


def after_title(path: Path) -> str:
    """The skill's text after its ``# Title`` line (the first line after the front matter that is not blank)."""
    lines = read(path).split("\n")
    end = lines.index("---", 1)
    rest = lines[end + 1:]
    title = next(index for index, line in enumerate(rest) if line.strip())
    assert rest[title].startswith("# "), f"{path}: the first line after the front matter is not a '# Title'"
    return "\n".join(rest[title + 1:])


def used_skills(text: str) -> set[str]:
    """The names on the skill's ``Uses skills:`` line (backticks and spaces around each name dropped)."""
    lines = _USES_SKILLS.findall(text)
    assert len(lines) == 1, f"expected exactly one 'Uses skills:' line, found {len(lines)}"
    return {name.strip().strip("`").strip() for name in lines[0].split(",") if name.strip()}


def registered_skill_names() -> set[str]:
    registry = load_skills_registry(factory_home() / "config" / "skills.yaml")
    return {skill.name for entries in registry.values() for skill in entries}


def factory_calls(text: str) -> list[str]:
    """Every ``sw-factory …`` call in the text: inline code spans, and fenced-code lines that start with one."""
    calls = list(_CALL_SPAN.findall(text))
    fenced = False
    for line in text.split("\n"):
        if _FENCE.match(line.strip()):
            fenced = not fenced
        elif fenced and line.strip().startswith("sw-factory "):
            calls.append(line.strip())
    return calls


def _subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser] | None:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return action.choices
    return None


def _options(parser: argparse.ArgumentParser) -> set[str]:
    return {option for action in parser._actions for option in action.option_strings}


def call_problems(call: str) -> list[str]:
    """Why ``call`` (``sw-factory <command> [<subcommand>] …``) is not a real command line of the CLI, if it is not.

    Placeholders such as ``<ID>`` and ``…`` are allowed anywhere; every ``--option`` must belong to the
    (sub)command it follows."""
    try:
        tokens = shlex.split(call)
    except ValueError:  # an apostrophe or an unpaired quote in a placeholder: whitespace is good enough
        tokens = call.split()
    parser = build_parser()
    rest = tokens[1:]
    path = "sw-factory"
    while rest and _NAME_TOKEN.fullmatch(rest[0]) and (choices := _subcommands(parser)) is not None:
        name = rest.pop(0)
        if name not in choices:
            return [f"{call!r}: '{path}' has no subcommand '{name}' (it has {', '.join(sorted(choices))})"]
        parser, path = choices[name], f"{path} {name}"
    problems = []
    for token in rest:
        if token.startswith("--"):
            option = token.split("=", 1)[0]
            if option not in _options(parser):
                problems.append(f"{call!r}: '{path}' has no option '{option}'")
    return problems


# --------------------------------------------------------------------------- the checks


def test_expected_skills_present():
    assert EXPECTED_SKILLS <= skill_names()


@pytest.mark.parametrize("skill_md", skill_files(), ids=lambda p: p.parent.name)
def test_skill_front_matter(skill_md):
    fm = front_matter(skill_md)
    assert fm["name"] == skill_md.parent.name
    assert isinstance(fm["description"], str) and len(fm["description"]) > 40


@pytest.mark.parametrize("skill_md", skill_files(), ids=lambda p: p.parent.name)
def test_every_skill_opens_with_the_defaults_preamble(skill_md):
    assert after_title(skill_md).startswith("\n" + DEFAULTS_PREAMBLE + "\n\n")


@pytest.mark.parametrize("skill_md", skill_files(), ids=lambda p: p.parent.name)
def test_skill_descriptions_start_only_on_request(skill_md):
    description = front_matter(skill_md)["description"]
    assert [trigger for trigger in UNASKED_TRIGGERS if trigger in description] == []
    assert "when the owner asks" in description.lower()


@pytest.mark.parametrize("md", skill_markdown(), ids=lambda p: p.relative_to(skills_dir()).as_posix())
def test_cli_commands_exist(md):
    assert set(_COMMAND.findall(read(md))) <= COMMANDS


@pytest.mark.parametrize("md", skill_markdown(), ids=lambda p: p.relative_to(skills_dir()).as_posix())
def test_cli_subcommands_and_options_exist(md):
    calls = factory_calls(read(md))
    problems = [problem for call in calls for problem in call_problems(call)]
    assert problems == []


@pytest.mark.parametrize("skill_md", skill_files(), ids=lambda p: p.parent.name)
def test_used_skills_registered(skill_md):
    assert used_skills(read(skill_md)) <= registered_skill_names()


@pytest.mark.parametrize("skill_md", skill_files(), ids=lambda p: p.parent.name)
def test_referenced_files_exist(skill_md):
    missing = [ref for ref in _REFERENCE.findall(read(skill_md)) if not (skill_md.parent / ref).is_file()]
    assert missing == []


def test_hard_stop_reference_lists_every_default_id():
    text = read(skills_dir() / "orchestrate" / "references" / "hard-stops.md")
    assert [stop for stop in DEFAULT_HARD_STOPS if f"`{stop}`" not in text] == []


# --------------------------------------------------------------------------- the guides


def test_guides_present():
    guides = factory_home() / "docs" / "guide"
    assert [name for name in GUIDES if not (guides / name).is_file()] == []


@pytest.mark.parametrize("md", guide_markdown(), ids=lambda p: p.relative_to(factory_home()).as_posix())
def test_guide_commands_exist(md):
    text = read(md)
    assert set(_COMMAND.findall(text)) <= COMMANDS
    problems = [problem for call in factory_calls(text) for problem in call_problems(call)]
    assert problems == []


# --------------------------------------------------------------------------- the lint itself


def test_call_problems_accepts_real_calls():
    for call in (
        "sw-factory --version",
        "sw-factory work new --track fix --slug <slug> --title \"<title>\"",
        "sw-factory approve <ID> spec --rev 2 --quote-file <file> --approver \"<name>\" --commit <sha>",
        "sw-factory prompt render <factory>/prompts/document-review.md --set revision=2 --out <file>",
        "sw-factory gate <ID> --spot-check=\"<criterion: evidence>\"",
        "sw-factory setup --project x --verify-quick \"pytest -q --no-header\" --verify-full pytest --approver a",
        "sw-factory role",
    ):
        assert call_problems(call) == [], call


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ("sw-factory work open --track fix", "has no subcommand 'open'"),
        ("sw-factory approve <ID> spec --quote_file x", "has no option '--quote_file'"),
        ("sw-factory role resolve tester --vendor claude", "has no option '--vendor'"),
        ("sw-factory --verbose", "has no option '--verbose'"),
    ],
)
def test_call_problems_rejects_unreal_calls(call, expected):
    problems = call_problems(call)
    assert len(problems) == 1 and expected in problems[0]


def test_factory_calls_reads_spans_and_fenced_lines():
    text = "Run `sw-factory work status <ID>` first.\n\n```text\nsw-factory gate <ID> --spot-check x\ngit status\n```\n"
    assert factory_calls(text) == ["sw-factory work status <ID>", "sw-factory gate <ID> --spot-check x"]


def test_used_skills_needs_exactly_one_line():
    assert used_skills("x\nUses skills: grilling, `research`\n") == {"grilling", "research"}
    with pytest.raises(AssertionError):
        used_skills("no such line\n")


def test_failure_review_example_loads_and_documented_commands_parse(tmp_path):
    from swfactory.config import load_project_config

    guide = factory_home() / "docs/guide"
    text = read(guide / "reference.md").split("## Independent failure assessment", 1)[-1]
    example = re.search(r"```yaml\n(.*?)\n```", text, re.DOTALL)
    assert example, "include a complete project example"
    path = tmp_path / "sw-factory.yaml"
    path.write_text(example[1], encoding="utf-8")
    settings = load_project_config(path).orchestration
    assert settings["failure_review"] == "lens-correctness" and settings["verification"] == "report"
    parser = build_parser()
    actions, kinds = set(), set()
    sources = [guide / "reference.md", guide / "using-the-factory.md",
               factory_home() / "docs/specs/2026-12-12-multi-model-orchestration-design.md"]
    sources.extend(skills_dir() / skill / "SKILL.md" for skill in ("task-loop", "orchestrate", "merge-gate"))
    for source in sources:
        commands = [cmd for cmd in factory_calls(read(source)) if cmd.startswith("sw-factory assessment ")]
        assert commands, f"missing assessment workflow in {source.name}"
        for cmd in commands:
            args = parser.parse_args(shlex.split(cmd)[1:])
            actions.add(args.action)
            if args.action == "request":
                kinds.add(args.kind)
                assert args.failed and args.exit_code != 0
                if args.kind == "quick":
                    assert args.author in ("openai", "claude")
                if args.kind == "full":
                    assert args.assignment_task and args.task.startswith("gate")
    assert actions == {"capture", "request", "run", "record", "pending"}
    assert kinds == {"quick", "acceptance", "full"}
