"""Configuration for the factory: role table, skills registry and a project's sw-factory.yaml.

Every loader collects all the problems it can find and raises one ``ConfigError`` carrying
them, so a person fixes a file in one pass. Model names live only in ``config/roles.yaml``;
nothing in this module names one.
"""
from __future__ import annotations

import copy
import os
import posixpath
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml

STAGES = ("plan", "design", "build", "test", "deploy", "maintain")
ROLE_VENDORS = ("host", "same", "other", "claude", "openai")
RUN_AS = ("main", "subagent", "headless")
ACCESS = ("write", "read-only", "no-product-edits")
BINDING_VENDORS = ("claude", "openai")
BRANCHING = ("per-item", "single")
MODES = ("review", "auto")
BUILDS = ("allow", "ask")
# Where a project keeps its records: in the product repo, or in a separate repo beside it (the product repos are then
# "targets" the records home points at).
LAYOUTS = ("in-repo", "beside")

# A project's factory settings, at its root; the file's presence marks the project as set up.
PROJECT_CONFIG = "sw-factory.yaml"
# The factory's folder in a project: work items, the test baseline, lessons and the dashboard.
PROJECT_FOLDER = "sw-factory"
# The records folder of a project in the ``beside`` layout.
RECORDS_FOLDER = ".sw-factory"
# What a per-item work branch name starts with unless the project says otherwise.
DEFAULT_BRANCH_PREFIX = "sw-factory/"

DEFAULT_HARD_STOPS = [
    "main-branch",
    "delete-data",
    "credentials",
    "installers-admin",
    "purchases",
    "auth-money-schema",
    "new-dependency",
    "production-data",
    "business-assumption",
]
# third-failed-round left the defaults in F24: a project that still lists it under hard_stops keeps the old stop at
# CHANGES in the last allowed review round, instead of Fix follow-ups for the open findings.
# Review rounds 1 to FULL_ROUNDS review the whole change; every later round only confirms the round before's
# findings are resolved (F24).
FULL_ROUNDS = 2
DEFAULT_MAX_ROUNDS = 5
# Report line counts for every project. Only an explicit limit can block a merge (F49).
DEFAULT_SIZE_CAP: int | None = None


class ConfigError(Exception):
    """A configuration file is missing, unreadable or invalid. ``problems`` lists every issue found."""

    def __init__(self, problems: list[str]) -> None:
        self.problems = list(problems)
        super().__init__("\n".join(self.problems))


def factory_home() -> Path:
    """The factory checkout: env ``FACTORY_HOME`` if set, else the repo root above ``tools/``."""
    env = os.environ.get("FACTORY_HOME")
    if env:
        return Path(env)
    return Path(__file__).resolve().parents[2]


# --------------------------------------------------------------------------- shared helpers

def _read_yaml(path: Path) -> Any:
    """Parse a YAML file (UTF-8, with or without a BOM; LF or CRLF) or raise ``ConfigError``."""
    try:
        text = path.read_text(encoding="utf-8-sig")
    except FileNotFoundError:
        raise ConfigError([f"{path}: file not found"]) from None
    except (OSError, UnicodeDecodeError) as err:
        raise ConfigError([f"{path}: cannot read file: {err}"]) from None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as err:
        raise ConfigError([f"{path}: invalid YAML: {' '.join(str(err).split())}"]) from None


def _is_str(value: Any) -> bool:
    return isinstance(value, str) and value.strip() != ""


def _is_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _is_str_list(value: Any) -> bool:
    return isinstance(value, list) and all(_is_str(item) for item in value)


def _expect_choice(prefix: str, key: str, value: Any, allowed: tuple[str, ...], problems: list[str]) -> None:
    if value is None:
        problems.append(f"{prefix}: {key} is required (one of {', '.join(allowed)})")
    elif not (isinstance(value, str) and value in allowed):
        problems.append(f"{prefix}: {key} {value!r} is not one of {', '.join(allowed)}")


def _merge(base: Any, override: Any) -> Any:
    """Deep-merge mappings (override wins field by field); anything else is replaced."""
    if isinstance(base, dict) and isinstance(override, dict):
        merged = dict(base)
        for key, value in override.items():
            merged[key] = _merge(base[key], value) if key in base else copy.deepcopy(value)
        return merged
    return copy.deepcopy(override)


# --------------------------------------------------------------------------- role table

@dataclass(frozen=True)
class Binding:
    """A model and reasoning effort."""

    model: str
    effort: str


@dataclass(frozen=True)
class RoleSpec:
    """One role: where it runs, what it may touch, and its binding and fallback per vendor."""

    name: str
    stage: str
    vendor: str
    run_as: str
    access: str
    bindings: dict[str, Binding]
    fallback: dict[str, Binding]


@dataclass
class RoleTable:
    roles: dict[str, RoleSpec]


_ROLE_KEYS = ("stage", "vendor", "run_as", "access", "bindings", "fallback")


def _build_bindings(prefix: str, kind: str, raw: Any, problems: list[str]) -> dict[str, Binding]:
    """Validate a ``bindings`` or ``fallback`` mapping: one binding per vendor, no more, no less."""
    result: dict[str, Binding] = {}
    if not isinstance(raw, dict):
        problems.append(f"{prefix}: {kind} must be a mapping with a binding for each of {', '.join(BINDING_VENDORS)}")
        return result
    for vendor in raw:
        if vendor not in BINDING_VENDORS:
            problems.append(f"{prefix}: {kind} has unknown vendor {vendor!r} (expected {', '.join(BINDING_VENDORS)})")
    for vendor in BINDING_VENDORS:
        if vendor not in raw:
            problems.append(f"{prefix}: {kind} is missing the {vendor} binding")
            continue
        entry = raw[vendor]
        where = f"{prefix}: {kind}.{vendor}"
        if not isinstance(entry, dict):
            problems.append(f"{where} must be a mapping with model and effort")
            continue
        for key in entry:
            if key not in ("model", "effort"):
                problems.append(f"{where} has unknown key {key!r}")
        valid = True
        for key in ("model", "effort"):
            if not _is_str(entry.get(key)):
                problems.append(f"{where}.{key} must be a non-empty string")
                valid = False
        if valid:
            result[vendor] = Binding(entry["model"], entry["effort"])
    return result


def _build_role(prefix: str, name: str, raw: Any, problems: list[str]) -> RoleSpec | None:
    """Validate one role mapping; append every problem found; return the role only if clean."""
    before = len(problems)
    if not isinstance(raw, dict):
        problems.append(f"{prefix}: must be a mapping")
        return None
    for key in raw:
        if key not in _ROLE_KEYS:
            problems.append(f"{prefix}: unknown field {key!r}")
    _expect_choice(prefix, "stage", raw.get("stage"), STAGES, problems)
    _expect_choice(prefix, "vendor", raw.get("vendor"), ROLE_VENDORS, problems)
    _expect_choice(prefix, "run_as", raw.get("run_as"), RUN_AS, problems)
    _expect_choice(prefix, "access", raw.get("access"), ACCESS, problems)
    bindings = _build_bindings(prefix, "bindings", raw.get("bindings"), problems)
    fallback = _build_bindings(prefix, "fallback", raw.get("fallback"), problems)
    if len(problems) > before:
        return None
    return RoleSpec(
        name=name,
        stage=raw["stage"],
        vendor=raw["vendor"],
        run_as=raw["run_as"],
        access=raw["access"],
        bindings=bindings,
        fallback=fallback,
    )


def load_role_table(path: Path, overrides: dict | None = None) -> RoleTable:
    """Load ``roles.yaml``, then apply a project's per-role overrides.

    An override is merged field by field onto the default role, so it can replace a single
    model or effort. The result must be valid: the default file is checked first, then each
    overridden role is checked again after the merge. Raises ``ConfigError`` listing every problem.
    """
    path = Path(path)
    data = _read_yaml(path)
    raw_roles = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(raw_roles, dict) or not raw_roles:
        raise ConfigError([f"{path.name}: expected a non-empty 'roles' mapping"])

    problems: list[str] = []
    roles: dict[str, RoleSpec] = {}
    for name, raw in raw_roles.items():
        if not isinstance(name, str):
            problems.append(f"{path.name}: role name {name!r} must be a string")
            continue
        spec = _build_role(f"{path.name}: role '{name}'", name, raw, problems)
        if spec is not None:
            roles[name] = spec
    if problems:
        raise ConfigError(problems)

    if overrides:
        if not isinstance(overrides, dict):
            raise ConfigError(["project override: roles must be a mapping of role name to override"])
        for name, override in overrides.items():
            if name not in raw_roles:
                problems.append(f"project override: unknown role {name!r}")
                continue
            if not isinstance(override, dict):
                problems.append(f"project override: role '{name}': must be a mapping")
                continue
            spec = _build_role(f"project override: role '{name}'", name, _merge(raw_roles[name], override), problems)
            if spec is not None:
                roles[name] = spec
        if problems:
            raise ConfigError(problems)
    return RoleTable(roles)


# --------------------------------------------------------------------------- skills registry

@dataclass(frozen=True)
class SkillReq:
    """A third-party skill a role requires or can use.

    ``read`` names files of the installed skill, besides its SKILL.md, that are bundled with it when the skill is
    inlined into a prompt as a lens's reference skill (``sw-factory prompt render --reference-skill``); each is a
    plain file name or a relative path inside the skill's folder.
    """

    name: str
    required: bool
    fallback: str | None
    interactive: bool
    read: tuple[str, ...] = ()


_SKILL_KEYS = ("name", "required", "fallback", "interactive", "read")


def _is_skill_file(value: Any) -> bool:
    """A relative path inside a skill's folder: no drive or root, no ``..``, forward slashes."""
    if not _is_str(value) or "\\" in value or ":" in value:
        return False
    parts = value.split("/")
    return not value.startswith("/") and all(part not in ("", ".", "..") for part in parts)


def _build_skill(where: str, raw: Any, problems: list[str]) -> SkillReq | None:
    before = len(problems)
    if not isinstance(raw, dict):
        problems.append(f"{where}: must be a mapping with a name")
        return None
    for key in raw:
        if key not in _SKILL_KEYS:
            problems.append(f"{where}: unknown key {key!r}")
    if not _is_str(raw.get("name")):
        problems.append(f"{where}: name is required (a non-empty string)")
    for key in ("required", "interactive"):
        if not isinstance(raw.get(key, False), bool):
            problems.append(f"{where}: {key} must be true or false")
    fallback = raw.get("fallback")
    if fallback is not None and not _is_str(fallback):
        problems.append(f"{where}: fallback must be a skill name or null")
    read = raw.get("read", [])
    if not isinstance(read, list) or not all(_is_skill_file(item) for item in read):
        problems.append(f"{where}: read must be a list of files inside the skill's folder, such as [tests.md]")
    elif any(item == "SKILL.md" for item in read) or len(set(read)) != len(read):
        problems.append(f"{where}: read lists a file twice (SKILL.md is always read)")
    if len(problems) > before:
        return None
    return SkillReq(
        name=raw["name"],
        required=raw.get("required", False),
        fallback=fallback,
        interactive=raw.get("interactive", False),
        read=tuple(read),
    )


def load_skills_registry(path: Path) -> dict[str, list[SkillReq]]:
    """Load ``skills.yaml``: the skills each role requires or can use.

    Keyed by role; the key ``"*"`` applies to every role. Per skill, ``required`` and
    ``interactive`` default to false, ``fallback`` to null and ``read`` to no extra files.
    """
    path = Path(path)
    data = _read_yaml(path)
    raw_roles = data.get("roles") if isinstance(data, dict) else None
    if not isinstance(raw_roles, dict) or not raw_roles:
        raise ConfigError([f"{path.name}: expected a non-empty 'roles' mapping"])

    problems: list[str] = []
    registry: dict[str, list[SkillReq]] = {}
    for role, entries in raw_roles.items():
        if not isinstance(role, str):
            problems.append(f"{path.name}: role name {role!r} must be a string")
            continue
        prefix = f"{path.name}: role '{role}'"
        if not isinstance(entries, list):
            problems.append(f"{prefix}: must be a list of skills")
            continue
        skills: list[SkillReq] = []
        seen: set[str] = set()
        for index, entry in enumerate(entries, start=1):
            skill = _build_skill(f"{prefix}, entry {index}", entry, problems)
            if skill is None:
                continue
            if skill.name in seen:
                problems.append(f"{prefix}: skill '{skill.name}' is listed twice")
                continue
            seen.add(skill.name)
            skills.append(skill)
        registry[role] = skills
    if problems:
        raise ConfigError(problems)
    return registry


# --------------------------------------------------------------------------- project config

@dataclass
class TargetConfig:
    """Settings of one product repo (a ``targets:`` entry, keyed by its normalized path); None means "not set"."""

    base_branch: str | None = None
    verify_quick: str | None = None
    verify_full: str | None = None
    builds: str | None = None
    design_notes: str | None = None


def normalize_target_path(path: str) -> str:
    """A target path as posix, relative, without a ``./`` prefix or a trailing ``/``; ``"."`` for the root."""
    return posixpath.normpath(path.strip().replace("\\", "/"))


def leaves_root(path: str) -> bool:
    """Whether a normalized target path is not inside the product root: absolute, ``..`` or below it, or with a
    drive."""
    return posixpath.isabs(path) or path == ".." or path.startswith("../") or ":" in path


def local_branch_name(name: str) -> str:
    """A base branch as its local name: ``origin/main``, the remote's copy as ``git symbolic-ref --short
    refs/remotes/origin/HEAD`` prints it, is taken as ``main``."""
    return name.removeprefix("origin/") or name


@dataclass
class ProjectConfig:
    """A project's ``sw-factory.yaml`` with every default filled in."""

    project: str
    base_branch: str
    branching: str
    work_branch: str | None
    mode: str
    approvers: list[str]
    verify_quick: str | None
    verify_full: str | None
    builds: str
    size_cap: int | None
    generated: list[str]
    max_rounds: int
    hard_stops: list[str]
    role_overrides: dict
    github_mirror: bool
    layout: str = "in-repo"
    product_root: str = ".."
    branch_prefix: str = DEFAULT_BRANCH_PREFIX
    targets: dict[str, TargetConfig] = field(default_factory=dict)
    sandbox_check: bool = True
    warnings: list[str] = field(default_factory=list)  # departures from the factory's defaults; never refuse
    orchestration: dict | None = None
    efficiency_environment: dict[str, str] | None = None
    coordination_remote: str | None = None


APPS = {"openai": "codex", "claude": "claude"}


def _profile(cfg: ProjectConfig, host: str) -> dict:
    key = APPS[host]
    return (cfg.orchestration or {}).get("profiles", {}).get(key, {})


def profile_peers(cfg: ProjectConfig, host: str, role: str) -> list[dict]:
    """All additional reviewers in declaration order, before round filtering."""
    return copy.deepcopy(_profile(cfg, host).get("reviewers", {}).get(role, []))


def profile_table(cfg: ProjectConfig, host: str) -> RoleTable:
    """Resolve project, lead, then host-specific overrides, leaving legacy roles untouched."""
    path = factory_home() / "config" / "roles.yaml"
    table = load_role_table(path, cfg.role_overrides)
    if cfg.orchestration is None:
        return table
    profile = _profile(cfg, host)
    if "author" not in table.roles:
        raise ConfigError(["missing lead role 'author'"])
    # The legacy defaults can differ by stage. One interactive session uses the
    # author's binding unless the profile explicitly selects another lead.
    lead = profile.get("lead", asdict(table.roles["author"].bindings[host]))
    main = {name: {"bindings": {host: lead}} for name, role in table.roles.items() if role.run_as == "main"}
    if "lead" in profile:
        overrides = _merge(cfg.role_overrides, main)
    else:
        overrides = _merge(main, cfg.role_overrides)
    result = load_role_table(path, _merge(overrides, profile.get("roles", {})))
    for name, role in result.roles.items():
        if role.run_as == "main" and (role.vendor not in ("host", host) or asdict(role.bindings[host]) != lead):
            raise ConfigError([f"main role {name!r} conflicts with the lead binding for {host}"])
    return result


def _check_peers(where: str, peers: Any, problems: list[str]) -> None:
    if not isinstance(peers, list):
        problems.append(f"{where}: expected a list of peers")
        return
    ids: set[str] = set()
    pairs: set[tuple[str, str]] = set()
    for index, peer in enumerate(peers):
        prefix = f"{where}[{index}]"
        if not isinstance(peer, dict):
            problems.append(f"{prefix}: expected a mapping")
            continue
        for key in peer.keys() - {"id", "provider", "model", "effort", "rounds"}:
            problems.append(f"{prefix}: unknown key {key!r}")
        name = peer.get("id")
        if not _is_str(name) or not re.fullmatch("[a-z][a-z0-9-]{0,31}", name) or name == "primary":
            problems.append(f"{prefix}: invalid or reserved peer id {name!r}")
        elif name in ids:
            problems.append(f"{prefix}: duplicate peer id {name!r}")
        else:
            ids.add(name)
        provider, model = peer.get("provider"), peer.get("model")
        _expect_choice(prefix, "provider", provider, ("openai", "claude", "gemini"), problems)
        _expect_choice(prefix, "rounds", peer.get("rounds"), ("first", "all"), problems)
        for key in ("model", "effort"):
            if not _is_str(peer.get(key)):
                problems.append(f"{prefix}: {key} must be a non-empty string")
        if _is_str(provider) and _is_str(model):
            if (provider, model) in pairs:
                problems.append(f"{prefix}: duplicate provider/model {provider}/{model}")
            pairs.add((provider, model))


def _check_orchestration(cfg: ProjectConfig, raw: Any, problems: list[str]) -> None:
    """Validate both profiles before a project can use either one."""

    if not isinstance(raw, dict):
        problems.append("orchestration must be a mapping")
        return
    for key in raw.keys() - {"profiles", "ownership", "verification", "failure_review"}:
        problems.append(f"orchestration: unknown key {key!r}")
    settings = {"ownership": False, "verification": "off", "profiles": {}, **raw}
    if not isinstance(settings["ownership"], bool):
        problems.append("orchestration.ownership must be true or false")
    if settings["verification"] is False:  # PyYAML reads unquoted off as false.
        settings["verification"] = "off"
    _expect_choice("orchestration", "verification", settings["verification"], ("off", "report", "required"), problems)
    profiles = settings["profiles"]
    if not isinstance(profiles, dict):
        problems.append("orchestration.profiles must be a mapping")
        return
    for key in profiles.keys() - set(APPS.values()):
        problems.append(f"orchestration.profiles: unknown host {key!r}")
    cfg.orchestration = settings
    for host, name in APPS.items():
        where = f"orchestration.profiles.{name}"
        profile = profiles.get(name, {})
        if not isinstance(profile, dict):
            problems.append(f"{where} must be a mapping")
            continue
        for key in profile.keys() - {"lead", "roles", "reviewers"}:
            problems.append(f"{where}: unknown key {key!r}")
        if "lead" in profile:
            lead = profile["lead"]
            if (not isinstance(lead, dict) or lead.keys() != {"model", "effort"}
                    or not all(_is_str(value) for value in lead.values())):
                problems.append(f"{where}.lead requires model and effort as non-empty strings")
                continue
        if not isinstance(profile.get("roles", {}), dict):
            problems.append(f"{where}.roles must be a mapping")
            continue
        try:
            table = profile_table(cfg, host)
        except ConfigError as err:
            problems.extend(f"{where}: {problem}" for problem in err.problems)
            continue
        if "failure_review" in settings:
            role = settings["failure_review"]
            if not _is_str(role) or role not in table.roles or table.roles[role].access != "read-only":
                problems.append(f"{where}: failure_review must name a read-only role")
        reviewers = profile.get("reviewers", {})
        if not isinstance(reviewers, dict):
            problems.append(f"{where}.reviewers must be a mapping")
            continue
        for role, peers in reviewers.items():
            if role not in table.roles or not role.startswith(("lens-", "doc-reviewer-")):
                problems.append(f"{where}.reviewers: unknown review category {role!r}")
                continue
            _check_peers(f"{where}.reviewers.{role}", peers, problems)


def _build_targets(file: str, raw: Any, problems: list[str]) -> dict[str, TargetConfig]:
    """The ``targets:`` mapping: normalized path -> settings. Unknown keys inside a target are ignored."""
    if not isinstance(raw, dict):
        problems.append(f"{file}: targets must be a mapping of a product repo's path to its settings")
        return {}
    targets: dict[str, TargetConfig] = {}
    for key, value in raw.items():
        if not _is_str(key):
            problems.append(f"{file}: targets: path {key!r} must be a non-empty string")
            continue
        path = normalize_target_path(key)
        where = f"{file}: targets.{path}"
        if leaves_root(path):
            problems.append(f"{where}: the path must be relative and inside the product root")
            continue
        if path in targets:
            problems.append(f"{where}: listed twice")
            continue
        if value is None:
            value = {}
        if not isinstance(value, dict):
            problems.append(f"{where} must be a mapping of settings")
            continue
        target = TargetConfig()
        for name in ("base_branch", "design_notes"):
            if value.get(name) is not None:
                if _is_str(value[name]):
                    setattr(target, name, local_branch_name(value[name]) if name == "base_branch" else value[name])
                else:
                    problems.append(f"{where}: {name} must be a non-empty string")
        verify = value.get("verify")
        if verify is not None and not isinstance(verify, dict):
            problems.append(f"{where}: verify must be a mapping with quick and full")
            verify = {}
        for step in ("quick", "full"):
            command = (verify or {}).get(step)
            if command is None:
                continue
            if _is_str(command):
                setattr(target, f"verify_{step}", command)
            else:
                problems.append(f"{where}: verify.{step} must be a non-empty string")
        builds = value.get("builds")
        if builds is not None:
            if isinstance(builds, str) and builds in BUILDS:
                target.builds = builds
            else:
                problems.append(f"{where}: builds {builds!r} is not one of {', '.join(BUILDS)}")
        targets[path] = target
    return targets


def load_project_config(path: Path) -> ProjectConfig:
    """Load a project's ``sw-factory.yaml``, fill defaults, and validate.

    Unknown top-level keys are ignored: the file also carries settings that later parts of
    the factory read (design section 6.2). Raises ``ConfigError`` listing every problem.
    """
    path = Path(path)
    file = path.name
    data = _read_yaml(path)
    if not isinstance(data, dict):
        raise ConfigError([f"{file}: expected a mapping of settings at the top level"])

    problems: list[str] = []
    warnings: list[str] = []

    def get(source: dict, key: str, default: Any) -> Any:
        value = source.get(key)
        return default if value is None else value

    def section(name: str) -> dict:
        value = get(data, name, {})
        if not isinstance(value, dict):
            problems.append(f"{file}: {name} must be a mapping")
            return {}
        return value

    def require_str(where: str, value: Any, *, required: bool = False) -> None:
        if not _is_str(value):
            problems.append(f"{file}: {where} is required (a non-empty string)" if required
                            else f"{file}: {where} must be a non-empty string")

    version = get(data, "version", 1)
    if not _is_int(version) or version != 1:
        problems.append(f"{file}: version {version!r} is not supported (expected 1)")

    project = data.get("project")
    require_str("project", project, required=True)

    base_branch = get(data, "base_branch", "main")
    require_str("base_branch", base_branch)

    branching = get(data, "branching", "per-item")
    _expect_choice(file, "branching", branching, BRANCHING, problems)

    work_branch = data.get("work_branch")
    if work_branch is not None:
        require_str("work_branch", work_branch)
    elif branching == "single":
        warnings.append(f"{file}: work_branch is not set although branching is 'single': name the branch the work goes on")
    if branching == "single" and work_branch is not None and work_branch == base_branch:
        # The factory's default is never to push to or merge into the base branch; the project departs from it.
        warnings.append(
            f"{file}: work_branch is the base_branch ('{base_branch}') although branching is 'single': "
            "the factory's default is a separate branch, which the owner merges"
        )

    mode = get(data, "mode", "review")
    _expect_choice(file, "mode", mode, MODES, problems)

    approvers = data.get("approvers")
    if approvers is None or approvers == []:
        warnings.append(f"{file}: approvers is not set: no one can approve a checkpoint in chat until it lists a name")
        approvers = []
    elif not _is_str_list(approvers):
        problems.append(f"{file}: approvers must be a list of names")

    verify = section("verify")
    for step in ("quick", "full"):
        if verify.get(step) is None:
            warnings.append(f"{file}: verify.{step} is not set: the factory has no {step} verify command to run")
        else:
            require_str(f"verify.{step}", verify.get(step))

    builds = get(data, "builds", "allow")
    _expect_choice(file, "builds", builds, BUILDS, problems)

    merge = section("merge")
    size_cap = get(merge, "size_cap", DEFAULT_SIZE_CAP)
    if size_cap is not None and (not _is_int(size_cap) or size_cap < 1):
        problems.append(f"{file}: merge.size_cap must be a positive integer or null")
    generated = get(merge, "generated", [])
    if not _is_str_list(generated):
        problems.append(f"{file}: merge.generated must be a list of glob patterns")

    review = section("review")
    max_rounds = get(review, "max_rounds", DEFAULT_MAX_ROUNDS)
    if not _is_int(max_rounds) or max_rounds < 1:
        problems.append(f"{file}: review.max_rounds must be a positive integer")

    hard_stops = get(data, "hard_stops", list(DEFAULT_HARD_STOPS))
    if not _is_str_list(hard_stops):
        problems.append(f"{file}: hard_stops must be a list of ids")

    role_overrides = get(data, "roles", {})
    if not isinstance(role_overrides, dict):
        problems.append(f"{file}: roles must be a mapping of role name to override")

    github_mirror = get(data, "github_mirror", False)
    if not isinstance(github_mirror, bool):
        problems.append(f"{file}: github_mirror must be true or false")

    layout = get(data, "layout", "in-repo")
    _expect_choice(file, "layout", layout, LAYOUTS, problems)
    product_root = get(data, "product_root", "..")
    require_str("product_root", product_root)
    branch_prefix = get(data, "branch_prefix", DEFAULT_BRANCH_PREFIX)
    if not _is_str(branch_prefix) or not branch_prefix.endswith("/"):
        problems.append(f"{file}: branch_prefix must be a non-empty string ending in '/'")
    sandbox_check = get(review, "sandbox_check", True)
    if not isinstance(sandbox_check, bool):
        problems.append(f"{file}: review.sandbox_check must be true or false")
    targets = _build_targets(file, get(data, "targets", {}), problems)

    # Optional evidence reuse must never make a normal full run unavailable.
    efficiency = data.get("efficiency")
    labels = efficiency.get("environment") if isinstance(efficiency, dict) else None
    if not isinstance(labels, dict) or not labels or not all(
        _is_str(key) and _is_str(value) for key, value in labels.items()
    ):
        labels = None

    if problems:
        raise ConfigError(problems)
    cfg = ProjectConfig(
        project=project,
        base_branch=base_branch,
        branching=branching,
        work_branch=work_branch,
        mode=mode,
        approvers=list(approvers),
        verify_quick=verify.get("quick"),
        verify_full=verify.get("full"),
        builds=builds,
        size_cap=size_cap,
        generated=list(generated),
        max_rounds=max_rounds,
        hard_stops=list(hard_stops),
        role_overrides=dict(role_overrides),
        github_mirror=github_mirror,
        layout=layout,
        product_root=product_root,
        branch_prefix=branch_prefix,
        targets=targets,
        efficiency_environment=labels,
        sandbox_check=sandbox_check,
        warnings=warnings,
    )
    if "orchestration" in data:
        _check_orchestration(cfg, data["orchestration"], problems)
    if "coordination" in data:
        shared = data["coordination"]
        if (not isinstance(shared, dict) or set(shared) != {"remote"}
                or not isinstance(shared["remote"], str)
                or not re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9._-]{0,79}", shared["remote"])):
            problems.append("coordination needs exactly one named Git remote, e.g. {remote: origin}")
        else:
            cfg.coordination_remote = shared["remote"]
        if cfg.orchestration is not None and not cfg.orchestration.get("ownership"):
            problems.append("coordination with orchestration requires orchestration.ownership: true")
    if problems:
        raise ConfigError(problems)
    return cfg


# --------------------------------------------------------------------------- whole-config check

@dataclass
class ConfigCheck:
    """What ``check_config_report`` found: ``errors`` fail the check, ``warnings`` only report a departure."""

    errors: list[str]
    warnings: list[str]


def _check_review_md(path: Path, table: RoleTable | None) -> ConfigCheck:
    """What is wrong with the ``REVIEW.md`` at ``path`` (nothing when there is no such file).

    A file that does not load is an error. One that loads is checked against ``table`` (the role table with the
    project's overrides) for a review panel that never runs on the other vendor, which is a warning, as are the
    file's own warnings; the panel check is skipped when there is no ``table`` to judge by.
    """
    # Imported here: reviewmd itself imports this module.
    from swfactory.reviewmd import check_panel_vendor_mix, load_review_md

    if not path.is_file():
        return ConfigCheck([], [])
    try:
        review = load_review_md(path)
    except ConfigError as err:
        return ConfigCheck(list(err.problems), [])
    warnings = list(review.warnings)
    if table is not None:
        warnings.extend(f"{path.name}: {problem}" for problem in check_panel_vendor_mix(review, table))
    return ConfigCheck([], warnings)


def check_config(project: Path | None = None) -> list[str]:
    """The errors of ``check_config_report``: every problem found, empty when all is well; never raises."""
    return check_config_report(project).errors


def check_config_report(project: Path | None = None) -> ConfigCheck:
    """Validate the factory's own config, and a project's ``sw-factory.yaml`` when given.

    ``project`` is a project folder or a ``sw-factory.yaml`` path. When a ``REVIEW.md`` sits next to the
    ``sw-factory.yaml`` it is checked too: that it loads, and that every track has a lens on the other vendor
    (judged with the project's role overrides, so only when its ``sw-factory.yaml`` is valid). Errors are what
    stops the factory working; warnings are departures from its defaults. Never raises ``ConfigError``.
    """
    home = factory_home()
    problems: list[str] = []
    warnings: list[str] = []

    overrides: dict | None = None
    sw_factory_yaml: Path | None = None
    project_loaded = False
    if project is not None:
        project = Path(project)
        sw_factory_yaml = project / PROJECT_CONFIG if project.is_dir() else project
        try:
            loaded = load_project_config(sw_factory_yaml)
            overrides = loaded.role_overrides
            warnings.extend(loaded.warnings)
            project_loaded = True
        except ConfigError as err:
            problems.extend(err.problems)

    table: RoleTable | None = None
    try:
        table = load_role_table(home / "config" / "roles.yaml", overrides)
    except ConfigError as err:
        problems.extend(err.problems)

    registry: dict[str, list[SkillReq]] | None = None
    try:
        registry = load_skills_registry(home / "config" / "skills.yaml")
    except ConfigError as err:
        problems.extend(err.problems)

    if table is not None and registry is not None:
        for role in registry:
            if role != "*" and role not in table.roles:
                problems.append(f"skills.yaml: role '{role}' is not in roles.yaml")

    if sw_factory_yaml is not None:
        review = _check_review_md(sw_factory_yaml.parent / "REVIEW.md", table if project_loaded else None)
        problems.extend(review.errors)
        warnings.extend(review.warnings)
    return ConfigCheck(problems, warnings)
