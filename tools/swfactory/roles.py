"""Role resolution: from a role in the role table to a concrete vendor, model and effort.

``vendor`` in the role table is either a fixed vendor or relative: ``host`` is the vendor of the
session the factory runs in, ``same`` and ``other`` are relative to the author of the work under
review (the host's vendor when the author is not given). Nothing here names a model; the
binding comes from the table.
"""
from __future__ import annotations

import copy
from dataclasses import asdict, dataclass
from typing import Literal

from swfactory.config import ConfigError, ProjectConfig, RoleTable, _merge, factory_home, load_role_table

Vendor = Literal["claude", "openai"]

_OTHER: dict[str, Vendor] = {"claude": "openai", "openai": "claude"}


def other_vendor(v: Vendor) -> Vendor:
    """The opposite vendor."""
    return _OTHER[v]


@dataclass(frozen=True)
class ResolvedRole:
    """A role bound to a vendor, model and effort for one run."""

    role: str
    vendor: Vendor
    model: str
    effort: str
    run_as: str
    access: str
    fallback_used: bool


def _resolve_vendor(rule: str, host: Vendor, author: Vendor | None) -> Vendor:
    reference = host if author is None else author
    if rule == "host":
        return host
    if rule == "same":
        return reference
    if rule == "other":
        return other_vendor(reference)
    return rule  # type: ignore[return-value]  # a fixed vendor; the table loader validated it


def resolve_role(
    table: RoleTable,
    role: str,
    host: Vendor,
    author: Vendor | None = None,
    use_fallback: bool = False,
) -> ResolvedRole:
    """Resolve ``role`` to the binding of its vendor (or its fallback binding when ``use_fallback``).

    Raises ``ConfigError`` when the role is not in the table.
    """
    spec = table.roles.get(role)
    if spec is None:
        raise ConfigError([f"unknown role {role!r} (known roles: {', '.join(sorted(table.roles))})"])
    vendor = _resolve_vendor(spec.vendor, host, author)
    binding = (spec.fallback if use_fallback else spec.bindings)[vendor]
    return ResolvedRole(
        role=role,
        vendor=vendor,
        model=binding.model,
        effort=binding.effort,
        run_as=spec.run_as,
        access=spec.access,
        fallback_used=use_fallback,
    )


def _profile(cfg: ProjectConfig, host: Vendor) -> dict:
    key = "codex" if host == "openai" else "claude"
    return (cfg.orchestration or {}).get("profiles", {}).get(key, {})


def profile_peers(cfg: ProjectConfig, host: Vendor, role: str) -> list[dict]:
    """All additional reviewers in declaration order, before round filtering."""
    return copy.deepcopy(_profile(cfg, host).get("reviewers", {}).get(role, []))


def profile_table(cfg: ProjectConfig, host: Vendor) -> RoleTable:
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
