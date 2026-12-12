"""Host adapters: plan how a resolved role runs on a host, and run the roles that need a vendor CLI.

A role runs one of three ways: the session itself does it (``main``), the host spawns a subagent
(``subagent``), or a vendor CLI runs it headless (``command``): ``codex exec`` for OpenAI models,
``claude -p`` for Claude models on a Codex host. Optional Gemini peers use an isolated
``agy --print`` review brief. For the other tools the prompt goes in on stdin. The reviewer's
text comes back as a file the adapter stamps with where it came from. The vendor CLI never
writes the result file itself: it writes a sibling ``<file>.partial``, and the adapter stamps that
and renames it onto the result file only when the run succeeded, so a failed, timed-out or
interrupted run can never leave something that looks like a verdict.

Every flag spelling the adapters pass to a vendor CLI is in ``CODEX_EXEC_FLAGS`` or
``CLAUDE_PRINT_FLAGS``, so a CLI rename is a one-line fix. No model name is written here; the
Claude subagent alias is derived from the model string the role table supplies.
"""
from __future__ import annotations

import contextlib
import fnmatch
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import warnings
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Literal

from swfactory.config import ConfigError
from swfactory.evidence import Observation, command_observation
from swfactory.reference import reference_marker
from swfactory.roles import ResolvedRole, Vendor
from swfactory.verdict import ReviewFormatError, parse_review_markdown

CODEX_EXE = "codex"
CLAUDE_EXE = "claude"
AGY_EXE = "agy"
AGY_VERSION = "1.5.30"
AGY_TIMEOUT_S = 600

CODEX_EXEC_FLAGS = {
    "command": "exec",
    "model": "-m",
    "config": "-c",
    "sandbox": "-s",
    "output_file": "-o",
    "events": "--json",
    "output_schema": "--output-schema",
    "stdin": "-",  # the prompt argument that means "read the prompt from stdin"
}
CODEX_EFFORT_KEY = "model_reasoning_effort"

CLAUDE_PRINT_FLAGS = {
    "print": "-p",
    "model": "--model",
    "effort": "--effort",
    "output_format": "--output-format",
    "permission_mode": "--permission-mode",
    "disallowed_tools": "--disallowedTools",  # variadic: ended by the next option
    "allowed_tools": "--allowedTools",  # variadic: keep it the last option on the command line
}
CLAUDE_OUTPUT_FORMAT = "json"
CLAUDE_PERMISSION_MODE = "plan"  # the read-only guard of a claude -p run (see plan_invocation)
CLAUDE_READ_ONLY_TOOLS = "Read,Grep,Glob"  # pre-approved so the run needs no prompt; not a limit on its tools
# Denied outright: a reviewer is one reviewer, so it starts no subagent (Agent) and runs no skill (Skill), not even
# the reference skill its prompt inlines as reading matter (decision F18).
CLAUDE_DENIED_TOOLS = "Agent,Skill"

# Environment variable holding extra arguments for every ``codex exec`` run, for example the
# Windows workaround ``-c windows.sandbox="unelevated"`` when Codex's elevated sandbox fails.
CODEX_ARGS_ENV = "FACTORY_CODEX_ARGS"

# Options the extra arguments may not carry, as a whole argument or its start (``--sandbox=...``, ``-sread-only``,
# every ``--dangerously-bypass...``): they would replace the sandbox, the approval policy, the output file or
# schema, or the working folder the factory chose for the run. ``--yolo`` is a hidden alias of
# ``--dangerously-bypass-approvals-and-sandbox`` (codex-cli 0.163.0: ``codex exec --yolo --yolo`` reports that
# argument as given twice), and ``--add-dir`` adds writable folders to the sandbox. ``-c key=value`` overrides
# are checked by key (below).
REFUSED_CODEX_ARGS = (
    "-s", "--sandbox",
    "-a", "--ask-for-approval", "--full-auto", "--approve-for-me", "--dangerously-bypass", "--yolo",
    "--add-dir",
    "-o", "--output-last-message", "--output-schema",
    "-C", "--cd",
)

# The same guard for ``-c`` / ``--config`` overrides, which could set what the options above set. A key (compared
# case-insensitively, with spaces and quotes removed) is refused when it is one of the first two names or a sub-key of
# one, or when it starts with one of the prefixes: ``sandbox_mode``, ``approval_policy``,
# ``sandbox_workspace_write.writable_roots`` / ``.network_access``, ``sandbox_permissions``,
# ``shell_environment_policy.inherit``. Every other key, such as ``windows.sandbox``, stays allowed.
REFUSED_CODEX_CONFIG_KEYS = ("sandbox_mode", "approval_policy")
REFUSED_CODEX_CONFIG_KEY_PREFIXES = ("sandbox_workspace_write", "sandbox_permissions", "shell_environment_policy")

# Role-name globs (first match wins) to the subagent definition that runs them on a Claude host.
AGENT_FOR_ROLE: dict[str, str] = {
    "lens-*": "lens-reviewer",
    "doc-reviewer-*": "doc-reviewer",
    "tester": "tester",
    "researcher": "researcher",
}

_MODEL_ALIAS = re.compile(r"^claude-([a-z]+)-")

# Batch files (the npm shims of the vendor CLIs are ``.cmd``) are run by cmd.exe, which re-reads the
# arguments: these characters would be treated as syntax, so such a run is refused instead.
_BATCH_SUFFIXES = (".cmd", ".bat")
_CMD_METACHARACTERS = "&|<>^%!\r\n"

PARTIAL_SUFFIX = ".partial"

_STDERR_TAIL_LINES = 20
_STDERR_TAIL_CHARS = 2000
_KILL_DRAIN_S = 10


# --------------------------------------------------------------------------- planning

@dataclass(frozen=True)
class Invocation:
    """How to run a resolved role.

    ``main``: the session does it. ``subagent``: spawn ``agent`` with ``model_alias``.
    ``command``: run ``argv`` with the prompt on stdin. ``sandbox`` is the access the run gets
    (``read-only`` or ``workspace-write``); it is stamped into the result header. Only a
    ``read-only`` role is held to ``read-only``: a ``write`` role and a ``no-product-edits`` role
    (the tester, who must build and run verify, and is kept from product edits by its prompt and
    agent) both get ``workspace-write``.
    """

    kind: Literal["main", "subagent", "command"]
    argv: list[str] | None
    agent: str | None
    model_alias: str | None
    effort: str
    sandbox: str


def _sandbox_for(access: str) -> str:
    return "read-only" if access == "read-only" else "workspace-write"


def _agent_for(role: str) -> str | None:
    for pattern, agent in AGENT_FOR_ROLE.items():
        if fnmatch.fnmatchcase(role, pattern):
            return agent
    return None


def _model_alias(model: str) -> str:
    found = _MODEL_ALIAS.match(model)
    if found is None:
        raise ConfigError([
            f"cannot derive a Claude subagent alias from model {model!r}: "
            f"the model id must match {_MODEL_ALIAS.pattern}"
        ])
    return found.group(1)


def _codex_argv(r: ResolvedRole, sandbox: str, out_path: Path, schema_path: Path | None) -> list[str]:
    flags = CODEX_EXEC_FLAGS
    argv = [
        CODEX_EXE, flags["command"],
        flags["model"], r.model,
        flags["config"], f'{CODEX_EFFORT_KEY}="{r.effort}"',
        flags["sandbox"], sandbox,
        flags["output_file"], str(out_path),
    ]
    if schema_path is not None:
        argv += [flags["output_schema"], str(schema_path)]
    return argv + [flags["stdin"]]


def _claude_argv(r: ResolvedRole) -> list[str]:
    flags = CLAUDE_PRINT_FLAGS
    return [
        CLAUDE_EXE, flags["print"],
        flags["model"], r.model,
        flags["effort"], r.effort,
        flags["output_format"], CLAUDE_OUTPUT_FORMAT,
        flags["permission_mode"], CLAUDE_PERMISSION_MODE,
        flags["disallowed_tools"], CLAUDE_DENIED_TOOLS,
        flags["allowed_tools"], CLAUDE_READ_ONLY_TOOLS,
    ]


def _agy_argv(r: ResolvedRole) -> list[str]:
    if (not r.role.startswith(("lens-", "doc-reviewer-")) or r.access != "read-only"
            or r.fallback_used or r.run_as == "main" or not r.model.strip() or r.model.startswith("-")
            or r.effort not in ("none", "low", "medium", "high", "xhigh", "max")):
        raise ConfigError(["Gemini requires an explicit model and effort for a read-only peer review"])
    return [
        AGY_EXE, "--model", r.model, "--effort", r.effort, "--mode", "plan", "--sandbox",
        "--disable-slash-commands", "--output-format", "text", "--print-timeout", f"{AGY_TIMEOUT_S}s",
        "--print", "Read only review.md in this folder. Follow its review brief. Return the verdict as Markdown.",
    ]


def plan_invocation(r: ResolvedRole, host: Vendor, out_path: Path, schema_path: Path | None = None) -> Invocation:
    """Decide how ``r`` runs on ``host``.

    A ``main`` role is done by the session. Any other OpenAI role runs through ``codex exec``.
    A Claude role on a Codex host runs through ``claude -p`` (always read-only). A Claude role on
    a Claude host is a subagent.

    What keeps ``claude -p`` read-only is plan mode (``--permission-mode plan``), not the tool list:
    ``--allowedTools Read,Grep,Glob`` pre-approves those tools, it does not restrict the run to them,
    and the v1 rehearsal saw such a reviewer run read-only shell commands (``git diff``, ``git show``)
    through Bash, which the lens needs. ``--disallowedTools Agent,Skill`` keeps the reviewer from starting
    subagents or skills. Denying writing tools by name and capping the turns (``--max-turns``) are plan-2 items.
    """
    if r.vendor == "gemini":
        if schema_path is not None:
            raise ConfigError(["Gemini reviews use Markdown without a schema file"])
        return Invocation("command", _agy_argv(r), None, None, r.effort, "read-only")
    sandbox = _sandbox_for(r.access)
    if r.run_as == "main":
        return Invocation("main", None, None, None, r.effort, sandbox)
    if r.vendor == "openai":
        return Invocation("command", _codex_argv(r, sandbox, out_path, schema_path), None, None, r.effort, sandbox)
    if host == "openai":
        return Invocation("command", _claude_argv(r), None, None, r.effort, "read-only")
    return Invocation("subagent", None, _agent_for(r.role), _model_alias(r.model), r.effort, sandbox)


def plan_command(r: ResolvedRole, out_path: Path, schema_path: Path | None = None) -> Invocation:
    """Plan an independent CLI process on either host, retaining the role's access restrictions."""
    inv = plan_invocation(r, "openai", out_path, schema_path)
    if inv.kind != "command":
        raise ValueError("the role requires an independent command")
    return inv


# --------------------------------------------------------------------------- running

@dataclass
class RunResult:
    """The outcome of ``run_invocation``. On failure there is no file at ``out_path``."""

    ok: bool
    exit_code: int | None
    out_path: Path
    stderr_tail: str
    suggest_fallback: bool
    observation: Observation | None = None


def _tail(text: str) -> str:
    lines = text.strip().splitlines()[-_STDERR_TAIL_LINES:]
    return "\n".join(lines)[-_STDERR_TAIL_CHARS:]


def _extra_codex_args(check: bool = True) -> list[str]:
    """The arguments in ``FACTORY_CODEX_ARGS``; ``ConfigError`` for unbalanced quotes, and (with ``check``) a refused
    option or a ``-c`` override of a sandbox or approval key. With ``check=False`` only the quotes are checked."""
    raw = os.environ.get(CODEX_ARGS_ENV, "")
    if not raw.strip():
        return []
    try:
        # Windows keeps the quotes (a TOML string such as "unelevated" needs them); POSIX strips them.
        extra = shlex.split(raw, posix=(os.name != "nt"))
    except ValueError as err:
        raise ConfigError([f"{CODEX_ARGS_ENV}: cannot split {raw!r} into arguments: {err}"]) from None
    if not check:
        return extra
    refused = [arg for arg in extra if arg.strip("\"'").startswith(REFUSED_CODEX_ARGS)]
    problems = [
        f"{CODEX_ARGS_ENV}: {arg!r} is not allowed: it would override the sandbox, approval, output-file or "
        "working-folder settings the factory gives every codex exec run (use -c key=value for other settings)"
        for arg in refused
    ]
    problems += [
        f"{CODEX_ARGS_ENV}: the -c override of {key.strip()!r} is not allowed: it would override the sandbox or "
        "approval settings the factory gives every codex exec run (other -c key=value settings are fine)"
        for key in _config_override_keys(extra) if _is_refused_config_key(key)
    ]
    if problems:
        raise ConfigError(problems)
    return extra


def _config_override_keys(extra: list[str]) -> list[str]:
    """The key of every ``-c`` / ``--config`` override in ``extra``: the part of its value before the first ``=``.

    Handles ``-c k=v``, ``-c=k=v``, ``-ck=v``, ``--config k=v`` and ``--config=k=v`` (all accepted by codex-cli
    0.163.0), with the quotes Windows keeps around an argument.
    """
    keys: list[str] = []
    args = iter(extra)
    for arg in args:
        bare = arg.strip("\"'")
        if bare in ("-c", "--config"):
            value = next(args, "")
        elif bare.startswith("--config="):
            value = bare[len("--config="):]
        elif bare.startswith("-c"):  # -c=key=value or -ckey=value
            value = bare[2:].removeprefix("=")
        else:
            continue
        keys.append(value.strip("\"'").partition("=")[0])
    return keys


def _is_refused_config_key(key: str) -> bool:
    """True for a ``-c`` key that would set the sandbox or the approvals (``REFUSED_CODEX_CONFIG_*``)."""
    key = re.sub(r"[\s\"']", "", key).lower()
    return (any(key == name or key.startswith(name + ".") for name in REFUSED_CODEX_CONFIG_KEYS)
            or key.startswith(REFUSED_CODEX_CONFIG_KEY_PREFIXES))


def _with_extra(argv: list[str], extra: list[str]) -> list[str]:
    """Insert ``extra`` just before the trailing stdin marker (or at the end when there is none)."""
    if not extra:
        return list(argv)
    stdin_marker = CODEX_EXEC_FLAGS["stdin"]
    if argv and argv[-1] == stdin_marker:
        return argv[:-1] + extra + argv[-1:]
    return argv + extra


class _CleanupError(Exception):
    """A command returned success but its cleanup failed."""


@contextlib.contextmanager
def _cleanup(errors: list[str], stage: str):
    """Try each step independently. A later failure must not hide the first one."""
    try:
        yield
    except Exception as exc:
        errors.append(f"cleanup failed during {stage}: {exc}")


def _kill_tree(proc: subprocess.Popen, job, errors: list[str]) -> None:
    """Try to stop only this invocation, including any children of a CLI shim."""
    with _cleanup(errors, "tree termination"):
        if job is not None:
            job.stop()
        elif os.name != "nt":
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)
    with _cleanup(errors, "process kill"):
        proc.kill()


def _stop(proc: subprocess.Popen, job, errors: list[str]) -> None:
    _kill_tree(proc, job, errors)
    with _cleanup(errors, "process wait"):
        proc.wait(timeout=_KILL_DRAIN_S)


def _run_tester(argv: list[str], prompt: str, timeout_s: int) -> tuple[int | None, str, str]:
    """Give this tester's process tree private scratch space without changing the parent's environment."""
    temp = tempfile.TemporaryDirectory(prefix="sft-")
    root = temp.name
    try:
        env = os.environ.copy()
        env.update(TEMP=root, TMP=root, TMPDIR=root)
        # pytest uses shlex.split on PYTEST_ADDOPTS. The last cache_dir override wins.
        cache = shlex.quote("cache_dir=" + (Path(root) / ".pytest_cache").as_posix())
        options = env.get("PYTEST_ADDOPTS", "")
        env["PYTEST_ADDOPTS"] = f"{options} -o {cache}" if options else f"-o {cache}"
        return _run_process(argv, prompt, timeout_s, env=env)
    finally:
        try:
            temp.cleanup()
        except OSError as exc:
            # Sandboxed accounts can leave folders that only the child can remove.
            warnings.warn(f"tester temporary folder retained at {root}: {exc}", RuntimeWarning)


def _run_process(argv: list[str], stdin_text: str, timeout_s: int, *,
                 env: dict[str, str] | None = None, cwd: Path | None = None) -> tuple[int | None, str, str]:
    """Run ``argv`` with ``stdin_text`` as UTF-8 stdin. Returns (exit code or None on timeout, stdout, stderr).

    Whatever ends the wait early (a timeout, ``KeyboardInterrupt``, ``SystemExit`` from a SIGTERM
    handler) attempts to stop the process tree. Interrupts are re-raised after cleanup.
    """
    popen_args: dict = {} if os.name == "nt" else {"start_new_session": True}
    if cwd is not None:
        popen_args["cwd"] = cwd
    if env is not None:
        popen_args["env"] = env
    payload = stdin_text.encode("utf-8")
    if os.name == "nt":
        from swfactory.windows_job import CommandJob, launcher
        argv = launcher(argv)
        payload = b"+" + payload
    job = None
    proc = subprocess.Popen(
        argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, **popen_args
    )
    errors: list[str] = []
    timed_out = interrupted = False
    try:
        if os.name == "nt":
            job = CommandJob(proc)
        try:
            out, err = proc.communicate(payload, timeout=timeout_s)
        except subprocess.TimeoutExpired:
            timed_out = True
            _kill_tree(proc, job, errors)
            out, err = b"", b""
            with _cleanup(errors, "output drain"):
                out, err = proc.communicate(timeout=_KILL_DRAIN_S)
    except BaseException:
        interrupted = True
        _stop(proc, job, errors)
        raise
    finally:
        if job is not None:
            with _cleanup(errors, "job close"):
                job.close()
        if interrupted and errors:
            with contextlib.suppress(Exception):  # stderr may already be closed
                print(*errors, sep="\n", file=sys.stderr)
    text_out = out.decode("utf-8", errors="replace").replace("\r\n", "\n")
    text_err = err.decode("utf-8", errors="replace").replace("\r\n", "\n")
    if errors:
        text_err = "\n".join([text_err.rstrip(), *errors]).strip()
        if not timed_out and proc.returncode == 0:
            raise _CleanupError(text_err)
    return (None if timed_out else proc.returncode), text_out, text_err


def _batch_file_problem(executable: str, argv: list[str]) -> str:
    """Why a batch-file run must be refused (empty when it may go ahead).

    cmd.exe re-reads the command line of a ``.cmd`` or ``.bat`` file, so an argument holding one of
    its metacharacters (an output path such as ``R&D\\o.md``) would be cut up and run as other
    commands. Anything started directly (an ``.exe``, a POSIX program) is not affected.
    """
    if Path(executable).suffix.lower() not in _BATCH_SUFFIXES:
        return ""
    for arg in [executable, *argv[1:]]:
        for char in _CMD_METACHARACTERS:
            if char in arg:
                return (
                    f"not run: {executable} is a batch file, so cmd.exe re-reads its arguments, and the argument "
                    f"{arg!r} contains {char!r}. Use paths and values without & | < > ^ % ! or a line break."
                )
    return ""


def _redirect_output(argv: list[str], out_path: Path, partial: Path) -> list[str]:
    """Point the CLI's own output-file option (``-o``) at ``partial`` instead of ``out_path``."""
    flag = CODEX_EXEC_FLAGS["output_file"]
    redirected = list(argv)
    for index in range(len(redirected) - 1):
        if redirected[index] == flag and redirected[index + 1] == str(out_path):
            redirected[index + 1] = str(partial)
    return redirected


def _discard(*paths: Path) -> None:
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:  # nothing more can be done; never hide the error that led here
            pass


def _agy_version(executable: str, cwd: Path) -> str:
    status, version, _ = _run_process([executable, "--version"], "", 10, cwd=cwd)
    return version.strip() if status == 0 else ""


def _run_agy(argv: list[str], brief: str, timeout_s: int) -> tuple[int | None, str, str]:
    """Run one authorized self-contained brief, never the checkout or other reviewers' files."""
    parent = Path(tempfile.gettempdir()).resolve()
    if any((path / ".git").exists() for path in (parent, *parent.parents)):
        raise OSError("Gemini review requires a temporary directory outside the checkout")
    with tempfile.TemporaryDirectory(dir=parent, prefix="sw-factory-agy-") as stage:
        cwd = Path(stage)
        if _agy_version(argv[0], cwd) != AGY_VERSION:
            raise OSError(f"Gemini review requires the approved agy version {AGY_VERSION}")
        (cwd / "review.md").write_text(brief, encoding="utf-8")
        return _run_process(argv, "", timeout_s, cwd=cwd)


def _reviewer_text(r: ResolvedRole, partial: Path, stdout: str) -> tuple[str, str]:
    """The reviewer's text and, when there is none, the reason. Codex writes ``-o``; Claude prints JSON."""
    if r.vendor == "gemini":
        try:
            parse_review_markdown(stdout, r.role)
        except ReviewFormatError:
            return "", "Gemini did not return a valid review verdict"
        return stdout.strip(), ""
    if r.vendor == "openai":
        if partial.is_file():
            written = partial.read_text(encoding="utf-8", errors="replace").replace("\r\n", "\n")
            if written.strip():
                return written.strip(), ""
        return stdout.strip(), "" if stdout.strip() else "the run produced no output"
    try:
        data = json.loads(stdout)
    except ValueError:
        return "", f"claude -p did not print JSON: {_tail(stdout) or 'no output'}"
    if not isinstance(data, dict) or data.get("is_error") or not isinstance(data.get("result"), str):
        detail = data.get("result") if isinstance(data, dict) else None
        return "", f"claude -p reported an error: {detail or _tail(stdout)}"
    text = data["result"].replace("\r\n", "\n").strip()
    return text, "" if text else "the run produced no output"


def _stamp(r: ResolvedRole, inv: Invocation, extra: list[str], reference: str | None,
           sandbox_check: bool = True) -> str:
    at = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = (f"<!-- factory: role={r.role} vendor={r.vendor} model={r.model} effort={r.effort} "
            f"sandbox={inv.sandbox} ")
    if reference is not None:
        line += f"reference={reference} "
    line += f"at={at}"
    if not sandbox_check:
        line += " sandbox-check=off"
    if extra:
        line += f" extra={json.dumps(' '.join(extra))}"
    return line + " -->"


def _execute(
    inv: Invocation, r: ResolvedRole, prompt_text: str, out_path: Path, partial: Path,
    argv: list[str], extra: list[str], timeout_s: int, sandbox_check: bool = True,
    capture_evidence: bool = False,
) -> RunResult:
    observation = None

    def failed(exit_code: int | None, why: str, suggest_fallback: bool = True) -> RunResult:
        _discard(out_path, partial)
        return RunResult(ok=False, exit_code=exit_code, out_path=out_path, stderr_tail=why,
                         suggest_fallback=suggest_fallback and r.vendor != "gemini",
                         observation=observation if r.vendor == "openai" else None)

    executable = shutil.which(argv[0])
    if executable is None:
        return failed(None, f"executable not found on PATH: {argv[0]}")
    refusal = _batch_file_problem(executable, argv)
    if refusal:
        return failed(None, refusal, suggest_fallback=False)  # the same arguments would fail with any binding

    out_path.parent.mkdir(parents=True, exist_ok=True)
    _discard(out_path, partial)  # nothing of an earlier run may pass for this run's output
    try:
        run = _run_tester if r.role == "tester" else _run_process
        if r.vendor == "gemini":
            timeout_s = min(timeout_s, AGY_TIMEOUT_S)
            run = _run_agy
        exit_code, stdout, stderr = run([executable, *argv[1:]], prompt_text, timeout_s)
    except _CleanupError as err:
        return failed(None, _tail(str(err)))
    except OSError as err:
        return failed(None, f"cannot start {argv[0]}: {err}")
    if capture_evidence and r.vendor == "openai":
        observation = command_observation(r.vendor, stdout)
    if exit_code is None:
        return failed(None, f"timed out after {timeout_s} s\n{_tail(stderr)}".strip())
    if exit_code != 0:
        return failed(exit_code, _tail(stderr) or f"{argv[0]} exited with code {exit_code}")

    if capture_evidence and observation is None:
        observation = command_observation(r.vendor, stdout)
    # JSON events may contain sensitive text. Never treat them as a review.
    text, problem = _reviewer_text(r, partial, "" if capture_evidence and r.vendor == "openai" else stdout)
    if problem:
        return failed(exit_code, problem)
    stamp = _stamp(r, inv, extra, reference_marker(prompt_text), sandbox_check)
    partial.write_text(f"{text}\n\n{stamp}\n", encoding="utf-8", newline="\n")
    os.replace(partial, out_path)
    return RunResult(ok=True, exit_code=exit_code, out_path=out_path, stderr_tail=_tail(stderr),
                     suggest_fallback=False, observation=observation)


def run_invocation(inv: Invocation, r: ResolvedRole, prompt_text: str, out_path: Path, timeout_s: int = 3600,
                   sandbox_check: bool = True, *, capture_evidence: bool = False) -> RunResult:
    """Run a ``command`` invocation: prompt on stdin, the reviewer's text to ``out_path``.

    The vendor CLI is pointed at ``<out_path>.partial``, never at ``out_path``. On success the text
    gets a trailing ``<!-- factory: ... -->`` stamp (role, vendor, model, effort, sandbox, the prompt's
    reference skill when its ``<!-- reference: ... -->`` line names one or ``none``, time and any extra Codex
    arguments) and the partial file is renamed onto ``out_path``. A missing
    executable, a non-zero exit, a timeout or an empty result deletes both files and returns
    ``ok=False`` with ``suggest_fallback=True``; so does an interrupt (``KeyboardInterrupt``,
    ``SystemExit``), after the attempt to stop the process tree, and the interrupt is re-raised.

    A batch file (``.cmd``, ``.bat``; the npm shim of a vendor CLI is one) is refused with
    ``suggest_fallback=False`` and nothing is created when an argument holds a character cmd.exe
    would re-interpret (``& | < > ^ % !`` or a line break). Extra Codex arguments come from the
    ``FACTORY_CODEX_ARGS`` environment variable; unbalanced quotes there, or an option in
    ``REFUSED_CODEX_ARGS`` (sandbox, approvals, output file or schema, working folder) or a ``-c`` override of a
    sandbox or approval key (``REFUSED_CODEX_CONFIG_KEYS``), raise ``ConfigError`` before anything is started,
    created or deleted. With ``sandbox_check=False`` (a project setting) only the quote check remains and the
    stamp says ``sandbox-check=off``.
    """
    if inv.kind != "command" or not inv.argv:
        raise ValueError(f"run_invocation runs command invocations only, not {inv.kind!r}")
    if r.vendor == "gemini" and (inv.argv != _agy_argv(r) or inv.sandbox != "read-only"):
        raise ConfigError(["Gemini review command differs from the approved invocation"])
    out_path = Path(out_path)
    partial = out_path.with_name(out_path.name + PARTIAL_SUFFIX)
    extra = _extra_codex_args(sandbox_check) if r.vendor == "openai" else []
    argv = _redirect_output(_with_extra(inv.argv, extra), out_path, partial)
    if capture_evidence and r.vendor == "openai":
        argv = _with_extra(argv, [CODEX_EXEC_FLAGS["events"]])
    try:
        return _execute(inv, r, prompt_text, out_path, partial, argv, extra, timeout_s, sandbox_check, capture_evidence)
    except BaseException:
        _discard(out_path, partial)
        raise
