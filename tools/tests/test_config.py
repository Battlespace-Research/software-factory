"""Tests for swfactory.config (role table, skills registry, project config) and the config CLI."""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from swfactory import __version__, cli
from swfactory.config import (
    DEFAULT_HARD_STOPS,
    Binding,
    ConfigCheck,
    ConfigError,
    SkillReq,
    check_config,
    check_config_report,
    factory_home,
    load_project_config,
    load_role_table,
    load_skills_registry,
    normalize_target_path,
)

# --------------------------------------------------------------------------- helpers

MINIMAL_PROJECT = {
    "project": "demo",
    "approvers": ["owner"],
    "verify": {"quick": "pytest -q", "full": "pytest"},
}

# role: (stage, vendor, run_as, access, claude binding, openai binding)
EXPECTED_ROLES = {
    "interviewer": ("plan", "host", "main", "write", ("claude-fable-5-1", "xhigh"), ("gpt-6.1-sol", "xhigh")),
    "researcher": ("plan", "host", "subagent", "read-only", ("claude-sonnet-5-5", "high"), ("gpt-6.1-sol", "high")),
    "author": ("design", "host", "main", "write", ("claude-fable-5-1", "xhigh"), ("gpt-6.1-sol", "xhigh")),
    "doc-reviewer-a": ("design", "same", "subagent", "read-only", ("claude-opus-5-5", "xhigh"), ("gpt-6.1-sol", "xhigh")),
    "doc-reviewer-b": ("design", "other", "headless", "read-only", ("claude-opus-5-5", "xhigh"), ("gpt-6-astra", "xhigh")),
    "implementer": ("build", "host", "main", "write", ("claude-opus-5-5", "xhigh"), ("gpt-6.1-sol", "xhigh")),
    "lens-correctness": ("build", "other", "headless", "read-only", ("claude-opus-5-5", "xhigh"), ("gpt-6.1-sol", "xhigh")),
    "lens-security": ("build", "other", "headless", "read-only", ("claude-opus-5-5", "xhigh"), ("gpt-6.1-sol", "xhigh")),
    "lens-maintainability": ("build", "same", "subagent", "read-only", ("claude-sonnet-5-5", "high"), ("gpt-6.1-sol", "high")),
    "lens-spec": ("build", "same", "subagent", "read-only", ("claude-opus-5-5", "high"), ("gpt-6.1-sol", "high")),
    "tester": ("test", "host", "subagent", "no-product-edits", ("claude-sonnet-5-5", "high"), ("gpt-6.1-sol", "high")),
    "release-checker": ("deploy", "host", "headless", "read-only", ("claude-sonnet-5-5", "high"), ("gpt-6.1-sol", "high")),
    "triage": ("maintain", "host", "headless", "read-only", ("claude-sonnet-5-5", "high"), ("gpt-6.1-sol", "high")),
}

# Every skill name later tasks (lint, readiness) may reference.
REQUIRED_REGISTERED_SKILLS = {
    "grilling", "grill-with-docs", "research", "domain-modeling", "last30days", "to-spec",
    "codebase-design", "diagram-design", "writing-plans", "subagent-driven-development",
    "to-tickets", "wayfinder", "implement", "tdd", "diagnosing-bugs",
    "verification-before-completion", "code-review", "security-review", "deploy-checklist",
    "triage", "incident-response", "handoff",
}


def default_roles_path() -> Path:
    return factory_home() / "config/roles.yaml"


def default_skills_path() -> Path:
    return factory_home() / "config/skills.yaml"


def real_roles_data() -> dict:
    return yaml.safe_load(default_roles_path().read_text(encoding="utf-8"))


def write_yaml(path: Path, data: object) -> Path:
    path.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    return path


def write_project(tmp_path: Path, **overrides: object) -> Path:
    """Write a sw-factory.yaml (minimal valid plus overrides; a None value drops the key)."""
    data = {**MINIMAL_PROJECT, **overrides}
    data = {k: v for k, v in data.items() if v is not None}
    return write_yaml(tmp_path / "sw-factory.yaml", data)


# --------------------------------------------------------------------------- factory_home

def test_factory_home_defaults_to_repo_root():
    home = factory_home()
    assert (home / "tools/swfactory/config.py").is_file()
    assert (home / "config/roles.yaml").is_file()


def test_factory_home_env_override(monkeypatch, tmp_path):
    monkeypatch.setenv("FACTORY_HOME", str(tmp_path))
    assert factory_home() == tmp_path


def test_factory_home_empty_env_is_ignored(monkeypatch):
    monkeypatch.setenv("FACTORY_HOME", "")
    assert (factory_home() / "config/roles.yaml").is_file()


# --------------------------------------------------------------------------- role table

def test_default_role_table_loads():
    t = load_role_table(factory_home() / "config/roles.yaml")
    assert t.roles["lens-correctness"].vendor == "other"
    assert t.roles["implementer"].bindings["claude"] == Binding("claude-opus-5-5", "xhigh")


def test_every_role_has_binding_and_fallback_for_both_vendors():
    t = load_role_table(factory_home() / "config/roles.yaml")
    for r in t.roles.values():
        assert set(r.bindings) == {"claude", "openai"} and set(r.fallback) == {"claude", "openai"}


def test_default_role_table_has_exactly_the_designed_roles():
    t = load_role_table(default_roles_path())
    assert set(t.roles) == set(EXPECTED_ROLES)


@pytest.mark.parametrize("role", sorted(EXPECTED_ROLES))
def test_default_role_values_match_design(role):
    stage, vendor, run_as, access, claude, openai = EXPECTED_ROLES[role]
    r = load_role_table(default_roles_path()).roles[role]
    assert (r.name, r.stage, r.vendor, r.run_as, r.access) == (role, stage, vendor, run_as, access)
    assert r.bindings["claude"] == Binding(*claude)
    assert r.bindings["openai"] == Binding(*openai)


@pytest.mark.parametrize("role", sorted(EXPECTED_ROLES))
def test_default_fallbacks_step_down(role):
    r = load_role_table(default_roles_path()).roles[role]
    # A fallback is never the same binding it replaces, on either vendor.
    for vendor in ("claude", "openai"):
        assert r.fallback[vendor] != r.bindings[vendor]
    # Opus and Fable roles fall back to Sonnet; the OpenAI side falls back to gpt-6-astra
    # (doc-reviewer-b already runs on it, so its fallback is gpt-6.1-sol).
    if r.bindings["claude"].model != "claude-sonnet-5-5":
        assert r.fallback["claude"].model == "claude-sonnet-5-5"
    expected_openai = "gpt-6.1-sol" if r.bindings["openai"].model == "gpt-6-astra" else "gpt-6-astra"
    assert r.fallback["openai"].model == expected_openai
    assert r.fallback["openai"].effort == r.bindings["openai"].effort


def test_unknown_vendor_rejected(tmp_path):
    data = real_roles_data()
    data["roles"]["lens-correctness"]["vendor"] = "banana"
    path = write_yaml(tmp_path / "roles.yaml", data)
    with pytest.raises(ConfigError) as e:
        load_role_table(path)
    assert any("lens-correctness" in p and "vendor" in p for p in e.value.problems)


def test_all_problems_collected_before_raising(tmp_path):
    data = real_roles_data()
    data["roles"]["lens-correctness"]["vendor"] = "banana"
    data["roles"]["tester"]["run_as"] = "sideways"
    data["roles"]["author"]["access"] = "root"
    del data["roles"]["implementer"]["bindings"]["openai"]
    data["roles"]["triage"]["fallback"]["claude"] = {"model": "", "effort": "high"}
    path = write_yaml(tmp_path / "roles.yaml", data)
    with pytest.raises(ConfigError) as e:
        load_role_table(path)
    problems = e.value.problems
    assert len(problems) == 5
    for role, word in [("lens-correctness", "vendor"), ("tester", "run_as"), ("author", "access"),
                       ("implementer", "openai"), ("triage", "model")]:
        assert any(role in p and word in p for p in problems), (role, problems)


def test_role_missing_a_vendor_binding_or_fallback_rejected(tmp_path):
    data = real_roles_data()
    del data["roles"]["tester"]["fallback"]["openai"]
    path = write_yaml(tmp_path / "roles.yaml", data)
    with pytest.raises(ConfigError) as e:
        load_role_table(path)
    assert any("tester" in p and "fallback" in p and "openai" in p for p in e.value.problems)


def test_unknown_role_field_and_stage_rejected(tmp_path):
    data = real_roles_data()
    data["roles"]["tester"]["colour"] = "red"
    data["roles"]["triage"]["stage"] = "party"
    path = write_yaml(tmp_path / "roles.yaml", data)
    with pytest.raises(ConfigError) as e:
        load_role_table(path)
    assert any("tester" in p and "colour" in p for p in e.value.problems)
    assert any("triage" in p and "stage" in p for p in e.value.problems)


@pytest.mark.parametrize("content", ["", "- a list\n- not a mapping\n", "roles: {}\n", "roles: [unclosed\n"])
def test_roles_file_with_wrong_shape_rejected(tmp_path, content):
    path = tmp_path / "roles.yaml"
    path.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        load_role_table(path)
    assert e.value.problems


def test_roles_file_missing_rejected(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_role_table(tmp_path / "nope.yaml")
    assert len(e.value.problems) == 1 and "nope.yaml" in e.value.problems[0]


def test_roles_file_with_crlf_and_bom_loads_the_same(tmp_path):
    text = default_roles_path().read_text(encoding="utf-8")
    path = tmp_path / "dir with spaces"
    path.mkdir()
    path = path / "roles.yaml"
    path.write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    assert load_role_table(path) == load_role_table(default_roles_path())


def test_project_override_replaces_one_binding():
    overrides = {"tester": {"bindings": {"claude": {"model": "x", "effort": "low"}}}}
    t = load_role_table(factory_home() / "config/roles.yaml", overrides=overrides)
    assert t.roles["tester"].bindings["claude"] == Binding("x", "low")
    assert t.roles["tester"].bindings["openai"].model == "gpt-6.1-sol"


def test_project_override_can_change_one_field_and_leaves_other_roles_alone():
    base = load_role_table(default_roles_path())
    t = load_role_table(default_roles_path(), overrides={
        "tester": {"bindings": {"claude": {"effort": "low"}}},
        "lens-security": {"vendor": "claude"},
    })
    assert t.roles["tester"].bindings["claude"] == Binding("claude-sonnet-5-5", "low")
    assert t.roles["lens-security"].vendor == "claude"
    untouched = set(base.roles) - {"tester", "lens-security"}
    assert all(t.roles[n] == base.roles[n] for n in untouched)


def test_project_override_does_not_change_the_default_table():
    load_role_table(default_roles_path(), overrides={"tester": {"vendor": "claude"}})
    assert load_role_table(default_roles_path()).roles["tester"].vendor == "host"


def test_project_override_problems_collected_and_name_the_override():
    overrides = {
        "ghost": {"vendor": "claude"},
        "tester": {"vendor": "banana", "colour": "red"},
        "triage": "not a mapping",
    }
    with pytest.raises(ConfigError) as e:
        load_role_table(default_roles_path(), overrides=overrides)
    problems = e.value.problems
    assert len(problems) == 4
    assert any("ghost" in p and "unknown role" in p for p in problems)
    assert any("tester" in p and "colour" in p and "override" in p for p in problems)
    assert any("tester" in p and "vendor" in p and "override" in p for p in problems)
    assert any("triage" in p and "mapping" in p for p in problems)


# --------------------------------------------------------------------------- skills registry

def test_skills_registry_loads_and_registers_every_skill():
    reg = load_skills_registry(default_skills_path())
    names = {s.name for skills in reg.values() for s in skills}
    assert REQUIRED_REGISTERED_SKILLS <= names


def test_skills_registry_marks_interactive_skills():
    reg = load_skills_registry(default_skills_path())
    interactive = {s.name for skills in reg.values() for s in skills if s.interactive}
    assert interactive == {"grilling", "grill-with-docs"}
    grilling = next(s for s in reg["interviewer"] if s.name == "grilling")
    assert grilling == SkillReq("grilling", True, "grill-me", True)


def test_skills_registry_assigns_skills_to_roles():
    reg = load_skills_registry(default_skills_path())

    def names(role: str) -> set[str]:
        return {s.name for s in reg[role]}

    assert {"grilling", "research", "domain-modeling"} <= names("interviewer")
    assert {"to-spec", "codebase-design", "diagram-design", "writing-plans", "to-tickets", "wayfinder"} <= names("author")
    assert {"tdd", "implement", "subagent-driven-development", "diagnosing-bugs"} <= names("implementer")
    assert {"verification-before-completion", "tdd"} <= names("tester")
    for lens in ("lens-correctness", "lens-security", "lens-maintainability", "lens-spec"):
        assert "code-review" in names(lens)
    assert "security-review" in names("lens-security")
    # Each lens's reference skill (F18): required for correctness and maintainability, optional for spec; the
    # files inlined with it; tdd falls back to superpowers' test-driven-development.
    reference = {role: {s.name: (s.required, s.fallback, s.read) for s in reg[role] if s.name != "code-review"}
                 for role in ("lens-correctness", "lens-maintainability", "lens-spec")}
    assert reference == {
        "lens-correctness": {"tdd": (True, "test-driven-development", ("tests.md", "mocking.md"))},
        "lens-maintainability": {"codebase-design": (True, None, ("DEEPENING.md",))},
        "lens-spec": {"domain-modeling": (False, None, ())},
    }
    # DESIGN-IT-TWICE.md tells its reader to spawn sub-agents and ask the user: never inlined.
    assert not any("DESIGN-IT-TWICE.md" in s.read for skills in reg.values() for s in skills)
    assert "deploy-checklist" in names("release-checker")
    assert {"triage", "incident-response"} <= names("triage")
    assert "handoff" in names("*")


def test_interactive_skills_only_in_interactive_roles():
    # Design section 13: interactive skills are never used inside unattended roles.
    table = load_role_table(default_roles_path())
    reg = load_skills_registry(default_skills_path())
    for role, skills in reg.items():
        if role == "*":
            assert not any(s.interactive for s in skills)
        elif any(s.interactive for s in skills):
            assert table.roles[role].run_as == "main"


def test_skills_registry_roles_exist_in_role_table():
    reg = load_skills_registry(default_skills_path())
    table = load_role_table(default_roles_path())
    assert set(reg) - {"*"} <= set(table.roles)


def test_skills_registry_fills_entry_defaults(tmp_path):
    path = write_yaml(tmp_path / "skills.yaml", {"roles": {"tester": [{"name": "tdd"}]}})
    assert load_skills_registry(path) == {"tester": [SkillReq("tdd", False, None, False)]}
    assert load_skills_registry(path)["tester"][0].read == ()


def test_skills_registry_reads_the_files_to_inline(tmp_path):
    path = write_yaml(tmp_path / "skills.yaml", {"roles": {"lens-x": [{"name": "s", "read": ["a.md", "notes/b.md"]}]}})
    assert load_skills_registry(path)["lens-x"][0].read == ("a.md", "notes/b.md")


@pytest.mark.parametrize("read", [
    "a.md", [""], ["/abs.md"], ["../up.md"], ["a/../b.md"], ["C:/x.md"], ["dir\\a.md"], ["./a.md"], [1],
    ["SKILL.md"], ["a.md", "a.md"],
])
def test_skills_registry_refuses_a_bad_read_list(tmp_path, read):
    path = write_yaml(tmp_path / "skills.yaml", {"roles": {"lens-x": [{"name": "s", "read": read}]}})
    with pytest.raises(ConfigError) as e:
        load_skills_registry(path)
    assert any("read" in problem for problem in e.value.problems)


def test_skills_registry_problems_collected(tmp_path):
    data = {"roles": {
        "tester": [
            {"required": True},                                  # no name
            {"name": "tdd", "required": "yes"},                  # not a bool
            {"name": "a", "colour": "red"},                      # unknown key
            {"name": "dup"}, {"name": "dup"},                    # duplicate
            "not-a-mapping",
        ],
        "implementer": "tdd",                                    # not a list
    }}
    path = write_yaml(tmp_path / "skills.yaml", data)
    with pytest.raises(ConfigError) as e:
        load_skills_registry(path)
    problems = e.value.problems
    assert len(problems) == 6
    assert any("tester" in p and "name" in p for p in problems)
    assert any("tester" in p and "required" in p for p in problems)
    assert any("tester" in p and "colour" in p for p in problems)
    assert any("tester" in p and "dup" in p for p in problems)
    assert any("tester" in p and "mapping" in p for p in problems)
    assert any("implementer" in p and "list" in p for p in problems)


# --------------------------------------------------------------------------- project config

def test_project_config_defaults(tmp_path):
    p = write_project(tmp_path)
    c = load_project_config(p)
    assert (c.size_cap, c.max_rounds, c.mode, c.branching, c.builds) == (None, 5, "review", "per-item", "allow")
    assert c.hard_stops == DEFAULT_HARD_STOPS
    assert (c.project, c.base_branch, c.work_branch) == ("demo", "main", None)
    assert (c.approvers, c.verify_quick, c.verify_full) == (["owner"], "pytest -q", "pytest")
    assert (c.generated, c.role_overrides, c.github_mirror) == ([], {}, False)


@pytest.mark.parametrize("cap", [None, 1000, 5000])
def test_size_cap_is_opt_in_and_preserves_explicit_limits(tmp_path, cap):
    assert load_project_config(write_project(tmp_path, merge={"size_cap": cap})).size_cap == cap


def test_default_hard_stops_are_the_nine_designed_ids():
    # third-failed-round left the defaults in F24: CHANGES in the last round opens follow-up Fix items instead.
    assert DEFAULT_HARD_STOPS == [
        "main-branch", "delete-data", "credentials", "installers-admin", "purchases",
        "auth-money-schema", "new-dependency", "production-data", "business-assumption",
    ]
    assert "third-failed-round" not in DEFAULT_HARD_STOPS


def test_project_config_hard_stops_default_is_a_copy(tmp_path):
    c = load_project_config(write_project(tmp_path))
    c.hard_stops.append("mutated")
    assert "mutated" not in DEFAULT_HARD_STOPS


def test_project_config_reads_every_key(tmp_path):
    p = write_project(
        tmp_path,
        version=1,
        base_branch="develop",
        branching="single",
        work_branch="sw-factory/work",
        mode="auto",
        approvers=["a", "b"],
        builds="ask",
        merge={"size_cap": 250, "generated": ["**/*.g.cs", "docs/gen/**"]},
        review={"max_rounds": 2},
        hard_stops=["main-branch", "xml-serialization"],
        roles={"tester": {"vendor": "claude"}},
        github_mirror=True,
    )
    c = load_project_config(p)
    assert (c.base_branch, c.branching, c.work_branch, c.mode) == ("develop", "single", "sw-factory/work", "auto")
    assert (c.approvers, c.builds, c.size_cap, c.max_rounds) == (["a", "b"], "ask", 250, 2)
    assert c.generated == ["**/*.g.cs", "docs/gen/**"]
    assert c.hard_stops == ["main-branch", "xml-serialization"]
    assert c.role_overrides == {"tester": {"vendor": "claude"}}
    assert c.github_mirror is True


def test_project_config_rejects_bad_mode_and_single_without_branch(tmp_path):
    p = write_project(tmp_path, mode="turbo", branching="single")
    with pytest.raises(ConfigError) as e:
        load_project_config(p)
    assert len(e.value.problems) == 1 and "mode" in e.value.problems[0] and "turbo" in e.value.problems[0]


def test_single_without_work_branch_is_a_warning(tmp_path):
    c = load_project_config(write_project(tmp_path, branching="single"))
    assert c.work_branch is None
    assert len(c.warnings) == 1 and "work_branch" in c.warnings[0] and "single" in c.warnings[0]


@pytest.mark.parametrize("base", [None, "develop"])  # None: base_branch left to its default, main
def test_single_on_the_base_branch_is_a_warning(tmp_path, base):
    c = load_project_config(write_project(tmp_path, base_branch=base, branching="single", work_branch=base or "main"))
    assert c.work_branch == (base or "main")
    assert len(c.warnings) == 1
    assert "work_branch" in c.warnings[0] and "base_branch" in c.warnings[0] and (base or "main") in c.warnings[0]


def test_project_config_per_item_ignores_a_work_branch_equal_to_the_base(tmp_path):
    c = load_project_config(write_project(tmp_path, branching="per-item", work_branch="main"))
    assert (c.branching, c.base_branch) == ("per-item", "main")


def test_project_config_missing_required_keys_all_reported(tmp_path):
    p = write_yaml(tmp_path / "sw-factory.yaml", {"version": 1})
    with pytest.raises(ConfigError) as e:
        load_project_config(p)
    assert len(e.value.problems) == 1 and "project" in e.value.problems[0]


def test_missing_approvers_is_a_warning(tmp_path):
    cfg = load_project_config(write_project(tmp_path, approvers=None))
    assert cfg.approvers == [] and any("approvers" in w for w in cfg.warnings)


def test_empty_approvers_is_a_warning(tmp_path):
    cfg = load_project_config(write_project(tmp_path, approvers=[]))
    assert cfg.approvers == [] and any("approvers" in w for w in cfg.warnings)


@pytest.mark.parametrize("step", ["quick", "full"])
def test_missing_verify_is_a_warning(tmp_path, step):
    other = "full" if step == "quick" else "quick"
    cfg = load_project_config(write_project(tmp_path, verify={other: "run it"}))
    assert getattr(cfg, f"verify_{step}") is None and getattr(cfg, f"verify_{other}") == "run it"
    assert len(cfg.warnings) == 1 and f"verify.{step}" in cfg.warnings[0]


def test_no_verify_section_warns_for_both_commands(tmp_path):
    cfg = load_project_config(write_project(tmp_path, verify=None))
    assert (cfg.verify_quick, cfg.verify_full) == (None, None)
    assert any("verify.quick" in w for w in cfg.warnings) and any("verify.full" in w for w in cfg.warnings)


def test_a_complete_project_has_no_warnings(tmp_path):
    assert load_project_config(write_project(tmp_path)).warnings == []


@pytest.mark.parametrize("overrides, word", [
    ({"branching": "tree"}, "branching"),
    ({"builds": "never"}, "builds"),
    ({"version": 2}, "version"),
    ({"merge": {"size_cap": 0}}, "size_cap"),
    ({"merge": {"size_cap": True}}, "size_cap"),
    ({"merge": {"size_cap": "big"}}, "size_cap"),
    ({"merge": {"generated": "*.g.cs"}}, "generated"),
    ({"review": {"max_rounds": 0}}, "max_rounds"),
    ({"review": {"max_rounds": 2.5}}, "max_rounds"),
    ({"hard_stops": "main-branch"}, "hard_stops"),
    ({"roles": ["tester"]}, "roles"),
    ({"github_mirror": "yes"}, "github_mirror"),
    ({"approvers": "owner"}, "approvers"),
    ({"layout": "nested"}, "layout"),
    ({"branch_prefix": "factory"}, "branch_prefix"),
    ({"branch_prefix": ""}, "branch_prefix"),
    ({"product_root": ""}, "product_root"),
    ({"review": {"sandbox_check": "no"}}, "sandbox_check"),
    ({"targets": ["plugins/radio"]}, "targets"),
    ({"targets": {"plugins/radio": "ask"}}, "targets.plugins/radio"),
    ({"targets": {"plugins/radio": {"builds": "maybe"}}}, "targets.plugins/radio: builds"),
    ({"targets": {"plugins/radio": {"verify": {"quick": 3}}}}, "verify.quick"),
    ({"targets": {"plugins/radio": {"verify": "q"}}}, "verify"),
    ({"targets": {"plugins/radio": {"base_branch": ""}}}, "base_branch"),
    ({"targets": {"../outside": {}}}, "targets.../outside"),
    ({"targets": {"plugins/radio": {}, "plugins\\radio/": {}}}, "listed twice"),
    ({"verify": {"quick": "", "full": "pytest"}}, "verify.quick"),
])
def test_project_config_rejects_bad_values(tmp_path, overrides, word):
    with pytest.raises(ConfigError) as e:
        load_project_config(write_project(tmp_path, **overrides))
    assert any(word in x for x in e.value.problems), e.value.problems


def test_project_config_unknown_top_level_keys_are_ignored(tmp_path):
    # sw-factory.yaml also carries keys later plans add (design 6.2: tracks, deploy paths, signals).
    c = load_project_config(write_project(tmp_path, deploy={"installer": "build.ps1"}))
    assert c.project == "demo"


@pytest.mark.parametrize("content", ["", "- a\n- b\n", "project: [unclosed\n"])
def test_project_config_wrong_shape_rejected(tmp_path, content):
    p = tmp_path / "sw-factory.yaml"
    p.write_text(content, encoding="utf-8")
    with pytest.raises(ConfigError) as e:
        load_project_config(p)
    assert e.value.problems


def test_project_config_missing_file_rejected(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_project_config(tmp_path / "sw-factory.yaml")
    assert "sw-factory.yaml" in e.value.problems[0]


def test_project_config_crlf_bom_and_spaces_in_path(tmp_path):
    folder = tmp_path / "my project"
    folder.mkdir()
    text = yaml.safe_dump(MINIMAL_PROJECT, sort_keys=False)
    (folder / "sw-factory.yaml").write_bytes(b"\xef\xbb\xbf" + text.replace("\n", "\r\n").encode("utf-8"))
    assert load_project_config(folder / "sw-factory.yaml").project == "demo"


def test_config_error_message_lists_every_problem():
    err = ConfigError(["one", "two"])
    assert err.problems == ["one", "two"]
    assert str(err).splitlines() == ["one", "two"]


# --------------------------------------------------------------------------- check_config

def test_check_config_factory_defaults_ok():
    assert check_config() == []


def test_check_config_project_dir_or_file_ok(tmp_path):
    folder = tmp_path / "my project"
    folder.mkdir()
    write_project(folder)
    assert check_config(folder) == []
    assert check_config(folder / "sw-factory.yaml") == []


def test_check_config_validates_project_role_overrides(tmp_path):
    write_project(tmp_path, roles={"tester": {"vendor": "banana"}, "ghost": {}})
    problems = check_config(tmp_path)
    assert any("tester" in p and "vendor" in p for p in problems)
    assert any("ghost" in p for p in problems)


LENSES = ("correctness", "security", "maintainability", "spec")
PANEL_TRACKS = {
    "fix": ["correctness", "security"],
    "feature": ["correctness", "security", "maintainability"],
    "epic": ["correctness", "security", "maintainability", "spec"],
}


def write_review_md(folder: Path, tracks: dict[str, list[str]] = PANEL_TRACKS) -> Path:
    """A valid REVIEW.md with all four lenses and the given tracks."""
    front = yaml.safe_dump({"lenses": list(LENSES), "tracks": tracks}, sort_keys=False)
    sections = "".join(f"## Lens: {lens}\n- check the {lens}\n\n" for lens in LENSES)
    path = folder / "REVIEW.md"
    path.write_text(f"---\n{front}---\n{sections}", encoding="utf-8")
    return path


def test_check_config_project_with_a_good_review_md_ok(tmp_path):
    write_project(tmp_path)
    write_review_md(tmp_path)
    assert check_config(tmp_path) == []
    assert check_config(tmp_path / "sw-factory.yaml") == []


def test_check_config_reports_review_md_load_problems(tmp_path):
    write_project(tmp_path)
    (tmp_path / "REVIEW.md").write_text("just prose, no front matter\n", encoding="utf-8")
    problems = check_config(tmp_path)
    assert len(problems) == 1 and "REVIEW.md" in problems[0] and "front matter" in problems[0]


def test_check_config_warns_about_a_track_with_no_other_vendor_lens(tmp_path):
    write_project(tmp_path)
    write_review_md(tmp_path, {**PANEL_TRACKS, "fix": ["maintainability"], "feature": ["spec"]})
    assert check_config(tmp_path) == []
    warnings = check_config_report(tmp_path).warnings
    assert len(warnings) == 2
    assert all(p.startswith("REVIEW.md: track ") and "other vendor" in p for p in warnings)
    assert any("'fix'" in p for p in warnings) and any("'feature'" in p for p in warnings)


def test_check_config_panel_check_uses_the_projects_role_overrides(tmp_path):
    write_project(tmp_path, roles={"lens-maintainability": {"vendor": "other"}})
    write_review_md(tmp_path, {**PANEL_TRACKS, "fix": ["maintainability"]})
    assert check_config_report(tmp_path) == ConfigCheck([], [])


def test_check_config_review_md_is_found_next_to_the_sw_factory_yaml_only(tmp_path):
    folder = tmp_path / "project"
    folder.mkdir()
    write_project(folder)
    write_review_md(tmp_path, {"fix": ["maintainability"]})  # beside the project folder, not in it
    assert check_config(folder) == []


def test_check_config_skips_the_panel_check_when_the_sw_factory_yaml_is_invalid(tmp_path):
    write_project(tmp_path, mode="turbo")
    write_review_md(tmp_path, {**PANEL_TRACKS, "fix": ["maintainability"]})
    report = check_config_report(tmp_path)
    assert len(report.errors) == 1 and "mode" in report.errors[0]
    assert report.warnings == []  # the vendor-mix warning needs a valid sw-factory.yaml to be judged


def test_check_config_reports_review_md_load_problems_even_when_the_sw_factory_yaml_is_invalid(tmp_path):
    write_project(tmp_path, mode="turbo")
    (tmp_path / "REVIEW.md").write_text("no front matter\n", encoding="utf-8")
    problems = check_config(tmp_path)
    assert any("mode" in p for p in problems) and any("REVIEW.md" in p for p in problems)


def test_check_config_reports_unknown_skill_role(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "config/roles.yaml").write_bytes(default_roles_path().read_bytes())
    write_yaml(home / "config/skills.yaml", {"roles": {"ghost": [{"name": "tdd"}], "*": [{"name": "handoff"}]}})
    monkeypatch.setenv("FACTORY_HOME", str(home))
    problems = check_config()
    assert len(problems) == 1 and "ghost" in problems[0]


def test_check_config_collects_problems_from_every_file(monkeypatch, tmp_path):
    home = tmp_path / "home"
    (home / "config").mkdir(parents=True)
    (home / "config/roles.yaml").write_text("roles: {}\n", encoding="utf-8")
    (home / "config/skills.yaml").write_text("roles: [oops\n", encoding="utf-8")
    monkeypatch.setenv("FACTORY_HOME", str(home))
    project = tmp_path / "proj"
    project.mkdir()
    write_yaml(project / "sw-factory.yaml", {"version": 1})
    problems = check_config(project)
    assert len(problems) >= 3
    for fragment in ("project", "roles.yaml", "skills.yaml"):
        assert any(fragment in p for p in problems), (fragment, problems)


# --------------------------------------------------------------------------- CLI

def test_cli_version(capsys):
    assert cli.main(["--version"]) == 0
    assert capsys.readouterr().out.strip() == "0.6.0" == __version__


def test_cli_without_command_prints_usage(capsys):
    assert cli.main([]) == 2
    assert "sw-factory" in capsys.readouterr().out


def test_cli_commands_set_matches_parser():
    parser = cli.build_parser()
    registered = {
        name
        for action in parser._actions
        if action.__class__.__name__ == "_SubParsersAction"
        for name in action.choices
    }
    assert registered == cli.COMMANDS == {
        "config", "role", "panel", "work", "approve", "gate", "setup", "skills", "prompt", "target", "session", "assessment",
        "efficiency", "coordination",
    }


def test_cli_config_check_ok(capsys):
    assert cli.main(["config", "check"]) == 0
    assert capsys.readouterr().out.strip() == "config ok"


def test_cli_config_check_project_problems_one_per_line(tmp_path, capsys):
    write_project(tmp_path, mode="turbo", branching="tree", builds="never")
    assert cli.main(["config", "check", "--project", str(tmp_path)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 3
    assert any("mode" in x for x in lines) and any("branching" in x for x in lines) and any("builds" in x for x in lines)


def test_cli_config_check_project_ok(tmp_path, capsys):
    write_project(tmp_path)
    assert cli.main(["config", "check", "--project", str(tmp_path / "sw-factory.yaml")]) == 0
    assert capsys.readouterr().out.strip() == "config ok"


def test_cli_config_check_reports_review_md_problems_one_per_line(tmp_path, capsys):
    write_project(tmp_path)
    write_review_md(tmp_path, {**PANEL_TRACKS, "fix": ["maintainability"], "feature": ["spec"]})
    assert cli.main(["config", "check", "--project", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[-1] == "config ok" and len(lines) == 3
    assert all(x.startswith("warning: REVIEW.md: ") and "other vendor" in x for x in lines[:-1])
    assert any("track 'fix'" in x for x in lines) and any("track 'feature'" in x for x in lines)


def test_cli_config_check_reports_a_review_md_that_does_not_load(tmp_path, capsys):
    write_project(tmp_path)
    write_review_md(tmp_path, {**PANEL_TRACKS, "feature": ["bogus"]})
    assert cli.main(["config", "check", "--project", str(tmp_path)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert len(lines) == 1 and lines[0].startswith("REVIEW.md: ") and "bogus" in lines[0]


def test_cli_config_check_project_with_review_md_ok(tmp_path, capsys):
    write_project(tmp_path)
    write_review_md(tmp_path)
    assert cli.main(["config", "check", "--project", str(tmp_path)]) == 0
    assert capsys.readouterr().out.strip() == "config ok"


def test_python_dash_m_runs_the_cli():
    done = subprocess.run([sys.executable, "-m", "swfactory", "--version"], capture_output=True, text=True, timeout=60)
    assert done.returncode == 0 and done.stdout.strip() == "0.6.0"


# --------------------------------------------------------------------------- layouts, targets and warnings

def test_beside_layout_with_targets_loads(tmp_path):
    cfg = load_project_config(write_project(
        tmp_path,
        layout="beside",
        targets={"plugins\\radio": {"verify": {"quick": "q1"}, "builds": "ask"}},
    ))
    assert cfg.layout == "beside" and cfg.product_root == ".."
    assert cfg.targets["plugins/radio"].verify_quick == "q1" and cfg.targets["plugins/radio"].builds == "ask"
    assert cfg.targets["plugins/radio"].verify_full is None and cfg.targets["plugins/radio"].base_branch is None


def test_layout_targets_and_prefix_default(tmp_path):
    cfg = load_project_config(write_project(tmp_path))
    assert (cfg.layout, cfg.product_root, cfg.branch_prefix) == ("in-repo", "..", "sw-factory/")
    assert cfg.targets == {} and cfg.sandbox_check is True


def test_a_target_reads_every_key_and_ignores_unknown_ones(tmp_path):
    cfg = load_project_config(write_project(tmp_path, targets={"ui": {
        "base_branch": "develop", "verify": {"quick": "q", "full": "f"}, "builds": "allow",
        "design_notes": "notes.md", "colour": "red"}, "lib/shared": None}))
    ui = cfg.targets["ui"]
    assert (ui.base_branch, ui.verify_quick, ui.verify_full, ui.builds, ui.design_notes) == (
        "develop", "q", "f", "allow", "notes.md")
    assert cfg.targets["lib/shared"].base_branch is None


def test_a_targets_base_branch_written_with_origin_names_the_local_branch(tmp_path):
    """``git symbolic-ref --short refs/remotes/origin/HEAD`` prints ``origin/main``; saved as is, the target's branch
    would be cut from ``origin/origin/main``."""
    cfg = load_project_config(write_project(tmp_path, targets={
        "ui": {"base_branch": "origin/develop"}, "lib/shared": {"base_branch": "origin/release/2"}}))
    assert cfg.targets["ui"].base_branch == "develop"
    assert cfg.targets["lib/shared"].base_branch == "release/2"  # the rest of the name keeps its slash


@pytest.mark.parametrize("raw", ["plugins\\radio", "./plugins/radio/", "plugins/radio"])
def test_target_paths_normalize(raw):
    assert normalize_target_path(raw) == "plugins/radio"


def test_root_target_is_dot():
    assert normalize_target_path("./") == "."
    assert normalize_target_path(".") == "."


def test_unknown_layout_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_project_config(write_project(tmp_path, layout="nested"))
    assert any("layout" in p and "nested" in p for p in e.value.problems)


def test_target_builds_outside_choices_is_an_error(tmp_path):
    with pytest.raises(ConfigError) as e:
        load_project_config(write_project(tmp_path, targets={"plugins/radio": {"builds": "maybe"}}))
    assert any("targets.plugins/radio" in p and "builds" in p for p in e.value.problems)


def test_branch_prefix_can_be_set(tmp_path):
    assert load_project_config(write_project(tmp_path, branch_prefix="work/")).branch_prefix == "work/"


def test_sandbox_check_defaults_on_and_can_be_off(tmp_path):
    assert load_project_config(write_project(tmp_path)).sandbox_check is True
    assert load_project_config(write_project(tmp_path, review={"sandbox_check": False})).sandbox_check is False


def test_config_check_prints_warnings_and_exits_0(tmp_path, capsys):
    write_project(tmp_path, approvers=None)
    assert cli.main(["config", "check", "--project", str(tmp_path)]) == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("warning: ") and "approvers" in lines[0]
    assert lines[-1] == "config ok"


def test_config_check_exits_1_on_errors(tmp_path, capsys):
    write_project(tmp_path, version=2)
    assert cli.main(["config", "check", "--project", str(tmp_path)]) == 1
    lines = capsys.readouterr().out.splitlines()
    assert any("version" in x for x in lines)
    assert "config ok" not in lines


def test_check_config_report_separates_errors_from_warnings(tmp_path):
    write_project(tmp_path, verify=None)
    report = check_config_report(tmp_path)
    assert report.errors == [] and len(report.warnings) == 2


def test_orchestration_opt_in(tmp_path):
    assert load_project_config(write_project(tmp_path)).orchestration is None
    path = write_project(tmp_path, orchestration={})
    assert load_project_config(path).orchestration == {"ownership": False, "verification": "off", "profiles": {}}
    path = write_project(tmp_path)
    with path.open("a") as f:
        f.write("orchestration: null\n")
    with pytest.raises(ConfigError, match="orchestration"):
        load_project_config(path)


@pytest.mark.parametrize("settings", [
    [], {"unknown": {}}, {"ownership": 1}, {"verification": "optional"}, {"profiles": []},
    {"failure_review": "missing"}, {"failure_review": "implementer"}, {"profiles": {"openai": {}}},
    {"profiles": {"claude": None}}, {"profiles": {"codex": {"lead": {"model": "x"}}}},
    {"profiles": {"codex": {"roles": {"bogus": {}}}}},
    {"profiles": {"codex": {"roles": {"author": {"bindings": {"openai": {"model": "different"}}}}}}},
    {"profiles": {"claude": {"reviewers": {"tester": []}}}},
])
def test_invalid_orchestration(tmp_path, settings):
    with pytest.raises(ConfigError, match="orchestration"):
        load_project_config(write_project(tmp_path, orchestration=settings))


@pytest.mark.parametrize("changes", [
    {"id": "primary"}, {"id": "bad/"}, {"id": "a" * 33}, {"provider": "strange"},
    {"model": " "}, {"effort": 3}, {"rounds": "last"}, {"typo": True},
    {"id": "extra"}, {"model": "one"},
])
def test_invalid_or_duplicate_peer(tmp_path, changes):
    peer = dict(id="extra", provider="gemini", model="one", effort="high", rounds="first")
    second = {**peer, "id": "second", "model": "two", **changes}
    profile = {"reviewers": {"lens-spec": [peer, second]}}
    with pytest.raises(ConfigError, match="lens-spec"):
        load_project_config(write_project(tmp_path, orchestration={"profiles": {"codex": profile}}))
