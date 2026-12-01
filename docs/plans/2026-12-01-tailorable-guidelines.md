# Tailorable Guidelines and Records Beside the Project — Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make every factory rule a default a project can tailor, and let a project keep all factory records in a separate git repo beside the product while the work happens in place in the product's own repos, with plain product commits.

**Architecture:** The records home is laid out exactly like an in-repo project, so the record-keeping code runs unchanged against it; a new `locate` module tells the records repo from the product root, and a new `targets` module drives the product repos (branch in place, branch check, diff, finish). Config gains a layout, per-repo target settings and a warnings list; refusals for rule departures become warnings. Skills get a shared "defaults, not rules" preamble, a tailoring loop and the beside-layout procedures.

**Tech Stack:** Python ≥ 3.11, PyYAML (only runtime dependency), pytest (dev), git; Markdown skills; JSON plugin manifests.

**Spec:** `docs/specs/2026-12-01-tailorable-guidelines-design.md` (approved 2026-12-01). Read it before any task; section numbers below (§) refer to it.

## Global Constraints

- Python ≥ 3.11; the only runtime dependency stays PyYAML. Runs on Windows (PowerShell 7, Git Bash) and Linux.
- Both layouts are supported: `in-repo` (today's, the default) behaves exactly as in 0.5.0 except that rule departures warn instead of refusing (§5.8).
- In the `beside` layout nothing is written into a product repo except its local `.git/info/exclude` (found with `git rev-parse --git-path info/exclude`, never by joining `.git/info/exclude`).
- The command never commits in, pushes, stashes or discards anything in a target repo. Target commits are made by the skills, with plain messages and no `Factory-*` trailers.
- Records-home commits keep the factory's trailers.
- Genuine errors still fail (§5.8): missing/unreadable file, YAML that doesn't parse, a value of the wrong type or outside its choices, a git failure, a write that would overwrite a record.
- Verdict exit codes are unchanged: `gate` 1 on FAIL; `panel combine` 1 on CHANGES, 2 on INCOMPLETE.
- `test_no_product_names` (F19): no product names, usernames or local paths in `docs/`, `skills/`, `prompts/`, `agents/`, `templates/`, `config/`, `tools/swfactory`, `README.md`. Tests and examples use neutral names (`plugins/radio`, `ui`, `lib/shared`).
- `test_skills_lint`: every command and option a skill mentions exists in `cli.py`; skill and CLI changes land in the same commit.
- Version 0.6.0, carrying decisions F38 onward.
- Work on `main` (owner's decision). The installed `sw-factory` runs from this working tree, so keep `main` green at every commit.
- Commit messages: the repo's `Area: summary` style, short and imperative; no plan, task or decision-review references, no co-author or attribution lines.
- Test gate (owner's rule): never pipe a test run into `tail`/`Select-Object`. Redirect to a file, check the exit code, then read the totals; a run is green only when the total matches the expected count and nothing aborted.

## Review Focus

1. **Target paths written the Windows way** (`plugins\radio`, `./plugins/radio/`, `.`) must name the same target as `plugins/radio`; a user typing either expects one entry. Test in Task 1.
2. **A target whose `.git` is a file** (a submodule or a worktree): the exclude file and the repo top must be found through git, not by path joining. Test in Task 6.
3. **Detached HEAD** in the records home (`work new`) or a target (`target start`) must stop with a message, never commit on a detached HEAD. Tests in Tasks 3 and 4.
4. **The owner's untracked files and the root's submodule pointer changes** must not block `target start`; only tracked-file changes do. Test in Task 4.
5. **Commands run from anywhere in the project** (product root, a target subfolder, inside the records home's work folder) find the same project. Tests in Task 2.
6. **Several sessions at once on one project** (the owner runs many sessions, each orchestrating items with subagents, all in the same product checkout and records home): two `work new` calls must not get the same id; one session's records commit must not sweep in another session's staged files; no session may switch a target away from another item's branch. Tests in Tasks 3 and 4.

---

### Task 0: Test environment and baseline

**Files:** none changed (`tools/.venv/` is already in `.gitignore`).

- [ ] **Step 1: Make the dev environment** (separate from the uv tool install, which it does not touch)

Run: `uv venv tools/.venv` then `uv pip install --python tools/.venv/Scripts/python.exe -e "tools[dev]"` (Linux: `tools/.venv/bin/python`).
Expected: pytest and PyYAML installed; `tools/.venv/Scripts/python -m pytest --version` prints a version.

- [ ] **Step 2: Record the baseline**

Run: `tools/.venv/Scripts/python -m pytest tools/tests -q > "$TEMP/sf-baseline.txt" 2>&1; echo "rc=$?"`, then read the file's last lines.
Expected: `rc=0`, `813 passed` (note any skips and why). If the count differs, stop and report it before changing code.

---

### Task 1: Config — layouts, targets, warnings

**Files:**
- Modify: `tools/swfactory/config.py` (constants, `ProjectConfig`, `load_project_config`, `_check_review_md`, `check_config`)
- Modify: `tools/swfactory/reviewmd.py:246-247` (the "every lens has a rule" problem), `ReviewConfig`
- Modify: `tools/swfactory/cli.py:100-107` (`_cmd_config_check`)
- Modify: `templates/project/sw-factory.yaml`
- Test: `tools/tests/test_config.py`, `tools/tests/test_reviewmd.py`

**Interfaces:**
- Produces (config.py):
  - `LAYOUTS = ("in-repo", "beside")`, `RECORDS_FOLDER = ".sw-factory"`, `DEFAULT_BRANCH_PREFIX = "sw-factory/"`
  - `@dataclass class TargetConfig: base_branch: str | None = None; verify_quick: str | None = None; verify_full: str | None = None; builds: str | None = None; design_notes: str | None = None`
  - `ProjectConfig`: `verify_quick: str | None`, `verify_full: str | None`; new fields appended with defaults: `layout: str = "in-repo"`, `product_root: str = ".."`, `branch_prefix: str = DEFAULT_BRANCH_PREFIX`, `targets: dict[str, TargetConfig] = field(default_factory=dict)`, `sandbox_check: bool = True`, `warnings: list[str] = field(default_factory=list)`
  - `normalize_target_path(path: str) -> str` — posix, relative, no `./` prefix, no trailing `/`; `"."` for the root
  - `@dataclass class ConfigCheck: errors: list[str]; warnings: list[str]`
  - `check_config_report(project: Path | None = None) -> ConfigCheck`; `check_config(project)` keeps returning a list, now `check_config_report(project).errors`
- Produces (reviewmd.py): `ReviewConfig.warnings: list[str] = field(default_factory=list)`
- YAML keys read: `layout`, `product_root`, `branch_prefix`, `targets: {<path>: {base_branch, verify: {quick, full}, builds, design_notes}}`, `review.sandbox_check`

- [ ] **Step 1: Write the failing tests** in `test_config.py`

```python
def test_beside_layout_with_targets_loads(tmp_path):
    cfg = load_project_config(write_yaml(tmp_path, BASE + "layout: beside\ntargets:\n  plugins\\radio:\n    verify: {quick: q1}\n    builds: ask\n"))
    assert cfg.layout == "beside" and cfg.product_root == ".."
    assert cfg.targets["plugins/radio"].verify_quick == "q1" and cfg.targets["plugins/radio"].builds == "ask"

@pytest.mark.parametrize("raw", ["plugins\\radio", "./plugins/radio/", "plugins/radio"])
def test_target_paths_normalize(raw): assert normalize_target_path(raw) == "plugins/radio"
def test_root_target_is_dot(): assert normalize_target_path("./") == "."

def test_unknown_layout_is_an_error(tmp_path):  # ConfigError naming "layout"
def test_target_builds_outside_choices_is_an_error(tmp_path):  # targets.X.builds: maybe -> ConfigError
def test_missing_approvers_is_a_warning(tmp_path):
    cfg = load_project_config(...)  # no approvers key
    assert cfg.approvers == [] and any("approvers" in w for w in cfg.warnings)
def test_missing_verify_is_a_warning(tmp_path):  # verify_quick is None, warning names verify.quick
def test_single_without_work_branch_is_a_warning(tmp_path):
def test_single_on_base_branch_is_a_warning(tmp_path):
def test_sandbox_check_defaults_on_and_can_be_off(tmp_path):
def test_config_check_prints_warnings_and_exits_0(tmp_path, capsys):
    # sw-factory.yaml without approvers: main(["config", "check", "--project", str(tmp_path)]) == 0
    # stdout has a line starting "warning: " and ends with "config ok"
def test_config_check_exits_1_on_errors(tmp_path, capsys):  # version: 2 -> 1
```

In `test_reviewmd.py`: `test_every_lens_with_a_rule_is_a_warning` — a REVIEW.md where every feature lens has a `when` rule loads, with the problem text in `cfg.warnings`.

- [ ] **Step 2: Run them to see them fail**

Run: `tools/.venv/Scripts/python -m pytest tools/tests/test_config.py tools/tests/test_reviewmd.py -q > "$TEMP/t1.txt" 2>&1; echo "rc=$?"`
Expected: rc=1; the new tests fail (`ImportError`/`AttributeError` for the new names).

- [ ] **Step 3: Implement**

In `load_project_config`, keep collecting `problems` (errors) and add a `warnings` list; move to `warnings` exactly: approvers missing/empty, `verify.quick`/`verify.full` missing, `work_branch` missing with `single`, `work_branch == base_branch` with `single`. Validate `layout` against `LAYOUTS`, `targets` as a mapping of normalized path → mapping (unknown keys inside a target ignored, like top-level keys), each target's `builds` against `BUILDS`, `branch_prefix` non-empty string ending in `/`, `review.sandbox_check` bool. `_check_review_md` returns `ConfigCheck`: load errors as errors; `ReviewConfig.warnings` and `check_panel_vendor_mix` results as warnings. `_cmd_config_check` prints each warning as `warning: <text>`, each error as before; exit 1 only on errors, else prints `config ok` and returns 0. With `verify_full` now optional, the in-repo gate's `verify-full` check fails with "no full verify command is set" when it is `None` (when it would run it), instead of passing `None` to `subprocess.run`; test it as `test_gate_verify_full_unset_fails_the_check` in `test_mergegate.py`. Add the new keys to `templates/project/sw-factory.yaml` with one comment line each (`layout: {{layout}}`; `product_root` "used only with layout: beside"; `branch_prefix: "sw-factory/"`; `targets: {}`; `review.sandbox_check: true`).

- [ ] **Step 4: Update existing tests whose behaviour changed on purpose**

Tests that assert a refusal for the four moved rules or the REVIEW.md rule/vendor-mix checks now assert the warning. Change nothing else.

- [ ] **Step 5: Run the whole suite**

Run: `tools/.venv/Scripts/python -m pytest tools/tests -q > "$TEMP/t1-all.txt" 2>&1; echo "rc=$?"`
Expected: rc=0; total = 813 + the new tests, none skipped beyond the baseline's.

- [ ] **Step 6: Commit** — `git add tools templates && git commit -m "Config: layouts, per-repo targets, and warnings for rule departures"`

---

### Task 2: Find a beside-layout project from anywhere

**Files:**
- Create: `tools/swfactory/locate.py`
- Modify: `tools/swfactory/tracks.py:31-40` (`find_project_root` delegates)
- Modify: `tools/swfactory/cli.py` (`_work_project_root`, `_cmd_approve`, `_cmd_gate`: add `--project PATH` to `approve` and `gate`)
- Test: `tools/tests/test_locate.py`

**Interfaces:**
- Consumes: `RECORDS_FOLDER`, `PROJECT_CONFIG`, `config._read_yaml`
- Produces:
  - `@dataclass(frozen=True) class ProjectPaths: records: Path; root: Path; layout: str`
  - `find_project(start: Path) -> ProjectPaths` — walk up from `start`; in each folder take `folder/sw-factory.yaml`, else `folder/.sw-factory/sw-factory.yaml`; the folder holding the file is `records`. Read only `layout` and `product_root` from it (no full validation). `beside` → `root = (records / product_root).resolve()`; otherwise `root = records`. Raises `FileNotFoundError` as `find_project_root` does today.
  - `find_project_root(start) -> Path` returns `find_project(start).records` (same meaning as today: where `sw-factory.yaml` lives).
  - `project_from_option(project: Path | None) -> ProjectPaths` in `cli.py`: `None` → `find_project(Path.cwd())`; a file → its folder; a folder → `find_project(folder)`.

- [ ] **Step 1: Write the failing tests**

```python
def beside(tmp_path):  # product/ with .sw-factory/sw-factory.yaml (layout: beside) and product/plugins/radio/src/
def test_from_product_root(tmp_path): p = find_project(product); assert (p.records, p.root, p.layout) == (product/".sw-factory", product, "beside")
def test_from_a_target_subfolder(tmp_path): assert find_project(product/"plugins"/"radio"/"src") == find_project(product)
def test_from_inside_the_records_work_folder(tmp_path): assert find_project(product/".sw-factory"/"sw-factory"/"work") == find_project(product)
def test_product_root_setting_is_respected(tmp_path):  # records outside the product, product_root: "../product"
def test_in_repo_project_unchanged(tmp_path): p = find_project(repo); assert p.records == p.root == repo and p.layout == "in-repo"
def test_no_project_raises(tmp_path):  # FileNotFoundError naming the start folder
def test_approve_and_gate_take_project_option():  # parser accepts --project for both
```

- [ ] **Step 2: Run to see them fail** — `pytest tools/tests/test_locate.py` → ImportError.
- [ ] **Step 3: Implement** `locate.py`; make `tracks.find_project_root` call it (import inside the function if needed to avoid a cycle); switch `_work_project_root`, `_cmd_approve`, `_cmd_gate` to `project_from_option(args.project)` and use `.records` where they used the root.
- [ ] **Step 4: Whole suite** (as Task 1 Step 5). Expected: rc=0, totals up by the new tests.
- [ ] **Step 5: Commit** — `"CLI: find a project whose records sit beside it; --project on approve and gate"`

---

### Task 3: Warnings in approve and work new; work items in the records home

**Files:**
- Modify: `tools/swfactory/approvals.py` (`_check_approver`, `Approval`, `record_approval`)
- Modify: `tools/swfactory/workitems.py:217-266` (`create_work_item`), `WorkItem`
- Modify: `tools/swfactory/cli.py` (`_cmd_approve`, `_cmd_work_new`, and a `_print_warnings(warnings: list[str]) -> None` helper printing `warning: …` to stderr; `work`, `approve`, `gate` call it with `cfg.warnings`)
- Test: `tools/tests/test_approvals.py`, `tools/tests/test_workitems.py`

**Interfaces:**
- Consumes: `ProjectConfig.layout`, `ProjectConfig.warnings`
- Produces:
  - `Approval.warnings: list[str] = field(default_factory=list)`; `_check_approver(cfg, approver) -> tuple[str, list[str]]`
  - `WorkItem.warnings: list[str] = field(default_factory=list)`
  - `approve` JSON output: `{"path": ..., "warnings": [...]}`; `work new` JSON gains `"warnings"`
  - Beside layout: `create_work_item` commits on the records repo's current branch, cuts no branch, returns `branch=None`.
  - Beside layout, for several sessions at once: `create_work_item` holds a lock from id allocation to commit. The lock file is the path `git rev-parse --git-path sw-factory-work.lock` names (resolved against the records repo), created with `os.open(..., O_CREAT | O_EXCL)` and removed in a `finally`. It waits up to `LOCK_TIMEOUT_S = 30` seconds (module constant, polling every 0.2 s) for another holder, then raises `GitError` naming the lock file and saying to delete it if no other session is running. It commits with a pathspec (`git commit -m <msg> -- <item folder>`) so files another session has staged are neither committed nor unstaged.

- [ ] **Step 1: Write the failing tests**

```python
def test_unlisted_approver_is_recorded_with_a_warning(...):  # replaces the refusal test
    rec = record_approval(work_dir, cfg, "spec", "1", "Approved", "someone-else", "abc123")
    assert rec.path.is_file() and "someone-else" in rec.warnings[0]
def test_existing_record_still_refused(...):  # unchanged: ApprovalError, nothing overwritten
def test_single_branch_guard_warns(git_repo, cfg_single):  # on main, not factory-work: item created on main, warning names the work branch
def test_detached_head_still_refused(git_repo, cfg_single):  # GitError, nothing committed
def test_beside_work_item_commits_on_the_records_branch(records_repo, cfg_beside):
    item = create_work_item(records_repo, cfg_beside, "fix", "radio-label", "Radio label")
    assert item.branch is None and current_branch(records_repo) == "main"
    assert run_git(records_repo, "log", "-1", "--format=%s") == f"{item.id}: open work item"
def test_beside_ids_count_items_already_in_the_records(records_repo, cfg_beside):  # second fix gets FIX-2
def test_beside_work_new_waits_for_the_lock(records_repo, cfg_beside, monkeypatch):  # lock file present, LOCK_TIMEOUT_S patched to 0.3 -> GitError naming the lock; no folder, no commit
def test_beside_lock_released_after_failure(records_repo, cfg_beside):  # a failing commit leaves no lock file; the next work new succeeds
def test_beside_commit_leaves_other_staged_files_alone(records_repo, cfg_beside):  # stage other.md first; after work new it is still staged and not in the item's commit
```

(`cfg_beside` fixture in `conftest.py`: `dataclasses.replace(cfg, layout="beside")`; `records_repo` = `make_git_repo(..., with_origin=False)`.)

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement.** Beside: treat like `single` without the guard and without a branch. In-repo `single` off its work branch: proceed on the current branch and add the warning; detached HEAD stays a `GitError`.
- [ ] **Step 4: Whole suite.** Expected rc=0.
- [ ] **Step 5: Commit** — `"Work items and approvals: warn on rule departures; open items in a records home"`

---

### Task 4: Targets — branch in place, check, finish, diff

**Files:**
- Create: `tools/swfactory/targets.py`
- Modify: `tools/swfactory/cli.py` (new `target` command group)
- Test: `tools/tests/test_targets.py`

**Interfaces:**
- Consumes: `ProjectPaths`, `ProjectConfig.targets/branch_prefix/base_branch/verify_*/builds`, `TargetConfig`, `normalize_target_path`, `WorkItem`, `run_git`, `current_branch`, `GitError`
- Produces:
  - `TARGETS_FILE = "targets.yaml"` (in the work folder; a list of entries `{path, branch, base, start}`)
  - `@dataclass class TargetState: path: str; branch: str; base: str; start: str`
  - `@dataclass class TargetCheck: path: str; ok: bool; on: str | None; detail: str; stray: list[str]`
  - `read_targets(work_dir: Path) -> list[TargetState]`; `write_targets(work_dir: Path, states: list[TargetState]) -> None`
  - `target_settings(cfg: ProjectConfig, path: str) -> TargetConfig` — the target's own values, each falling back to the project's (`base_branch` falls back to `None`, resolved by `default_base`)
  - `default_base(repo: Path, cfg: ProjectConfig, path: str) -> str` — target setting, else `git symbolic-ref --short refs/remotes/origin/HEAD` minus `origin/`, else `cfg.base_branch`
  - `start_target(paths: ProjectPaths, cfg: ProjectConfig, item: WorkItem, path: str, allow_dirty: bool = False) -> TargetState`
  - `check_target(paths: ProjectPaths, item: WorkItem, path: str, fix: bool = False) -> TargetCheck`
  - `finish_target(paths: ProjectPaths, item: WorkItem, path: str, delete_branch: bool = False) -> str` (returns the branch now checked out)
  - `target_heads(paths: ProjectPaths, item: WorkItem) -> dict[str, str]` (path → HEAD sha)
  - `target_diff(paths: ProjectPaths, item: WorkItem) -> str` — per target: a line `### <path> (<start>..<head>)` then `git -C <repo> diff <start>..HEAD`
  - CLI: `target start <ID> <PATH> [--allow-dirty] [--project P]`, `target check <ID> [PATH] [--fix] [--project P]` (all targets when PATH is left out; exit 0 when every target is on its branch afterwards, else 1), `target finish <ID> <PATH> [--delete-branch] [--project P]`, `target diff <ID> [--project P]`, `target list <ID> [--project P]` (JSON: entries plus heads). Paths are taken relative to the product root.

Behaviour that the tests pin:
- `start_target`: the target folder must be a repo top (`git rev-parse --show-toplevel` resolves to it). Tracked changes (`git status --porcelain --untracked-files=no --ignore-submodules=all`) refuse with a `GitError` that lists them and says to commit or set them aside, unless `allow_dirty`. Detached HEAD is not a refusal here: starting switches away from it. Branch = `f"{cfg.branch_prefix}{item.id}-{item.slug}"`; existing branch → `git switch`; else `git switch -c <branch> <base>`, using `origin/<base>` when the local base is missing. `start` = HEAD after the switch for a new branch, or the stored entry's `start` for an existing one. The entry is written to `targets.yaml` (replacing one with the same path).
- `check_target`: on the branch → ok. Otherwise `stray` = `git rev-list <branch>..HEAD` (up to 20, newest first) and, with `fix`, `git switch <branch>` (a `GitError` from git is reported in `detail`, `ok=False`). Stray commits are listed, never applied.
- Another item's branch (several sessions share the checkout; one item per target at a time): a branch that starts with the branch prefix and is not this item's. `start_target` refuses with a `GitError` naming that branch and saying to finish or set that item aside first (the target stays where it is). `check_target(fix=True)` never switches away from such a branch: it returns `ok=False` with the branch in `detail`. `check_target` takes the prefix from the stored entry's branch (its value with the trailing `<ID>-<slug>` removed).
- `finish_target`: switches to the entry's base; with `delete_branch`, `git branch -d` (git refuses an unmerged branch; that error propagates).
- No function commits or pushes.

- [ ] **Step 1: Write the failing tests** (fixture: `product` repo with origin; `product/plugins/radio` its own repo with origin; a records repo with one work item `FIX-1-radio-label`)

```python
def test_start_cuts_the_branch_from_base_in_place(...):
    s = start_target(paths, cfg_beside, item, "plugins/radio")
    assert current_branch(radio) == "sw-factory/FIX-1-radio-label" and s.base == "main"
    assert read_targets(item.path) == [s]
def test_start_uses_the_branch_prefix_setting(...):  # branch_prefix "me/" -> "me/FIX-1-radio-label"
def test_start_refuses_tracked_changes(...):  # GitError names the file; branch not created
def test_start_ignores_untracked_files(...)
def test_start_ignores_submodule_pointer_changes_in_the_root(...):  # root has a gitlink whose checkout moved
def test_start_allow_dirty_carries_changes(...)
def test_start_root_repo_target_dot(...):  # path "." -> branch in the product root
def test_start_from_detached_head(...):  # target detached at its base: start succeeds on the new branch
def test_start_existing_branch_keeps_start(...)
def test_check_on_branch_is_ok(...)
def test_check_detached_fix_switches_back(...):  # git switch --detach; check(fix=True).ok and current_branch == branch
def test_check_lists_stray_commits_without_applying(...)
def test_start_refuses_a_target_on_another_items_branch(...):  # radio on sw-factory/FIX-2-other: GitError names it, still on that branch
def test_check_fix_leaves_another_items_branch_alone(...):  # after start, switch radio to sw-factory/FIX-2-other by hand: check(fix=True).ok is False, still on FIX-2-other
def test_finish_returns_to_base_and_deletes_merged_branch(...)
def test_finish_keeps_unmerged_branch(...):  # GitError, branch still there
def test_diff_has_a_section_per_target(...)
def test_default_base_from_origin_head(...)
def test_cli_target_check_exit_codes(...)  # 0 when all on branch, 1 otherwise
```

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement** `targets.py` and the `target` commands.
- [ ] **Step 4: Whole suite.** Expected rc=0.
- [ ] **Step 5: Commit** — `"Targets: work items branch the product's repos in place"`

---

### Task 5: Panel and gate across targets

**Files:**
- Modify: `tools/swfactory/panel.py` (`parse_target_commits`), `tools/swfactory/mergegate.py` (`run_gate_beside`, a shared verify runner), `tools/swfactory/cli.py` (`_task_lenses`, `_cmd_panel_combine`, `_cmd_gate`)
- Test: `tools/tests/test_panel.py`, `tools/tests/test_mergegate.py`

**Interfaces:**
- Consumes: `read_targets`, `target_heads`, `target_settings`, `ProjectPaths`, `_base_refs`, `_base_merged`, `_changed_lines`, `_spot_check`, `_run_check`, `_earlier_run_passed`
- Produces:
  - Beside panel summary `Commit:` value: `"<path>@<sha>, <path>@<sha>"` in `targets.yaml` order (the in-repo value stays a bare sha)
  - `parse_target_commits(value: str) -> dict[str, str]` (panel.py)
  - `_run_verify(command: str | None, cwd: Path, builds: str, run_verify: bool, builds_approved: bool, label: str) -> tuple[bool, str]` (mergegate.py); `_verify_full` delegates to it
  - `run_gate_beside(paths: ProjectPaths, cfg: ProjectConfig, item: WorkItem, reviewed: str, spot_check: str, run_verify: bool = True, builds_approved: bool = False, verified: tuple[str, str] | None = None) -> GateReport`

Behaviour:
- `_task_lenses` (beside): `code-lines` = sum of `code_lines(paths.root / s.path, s.start, "HEAD", ignore)` over the targets; `--start` is not needed in the beside layout.
- `panel combine` (beside) with no `--commit`: the value above, from `target_heads`.
- `run_gate_beside` checks, named `<check> <path>` per target: `base-merged`, `reviewed-commit` (HEAD equals the reviewed sha for that path and no tracked changes, ignoring submodules; a target missing from the reviewed value fails), `size-cap` (`git diff --numstat <base>...HEAD` in the target, `cfg.generated` excluded, against `cfg.size_cap`). Then `verify-full`, once per distinct full command across the targets (target setting, else project), run with `cwd=paths.root`; a target with no command fails its check with "no full verify command is set for <path>"; `builds: ask` (target, else project) needs `builds_approved`. `verified` (beside): the report file must exist under `paths.records`, and `_earlier_run_passed(text, reviewed)` must hold. `id-unused-on-base`: passes with detail "ids are allocated in the records home". `spot-check` once.
- `_cmd_gate` dispatches on `cfg.layout`; the report is written to the work folder as today.

- [ ] **Step 1: Write the failing tests**

```python
def test_parse_target_commits(): assert parse_target_commits("ui@a1, plugins/radio@b2") == {"ui": "a1", "plugins/radio": "b2"}
def test_combine_beside_records_each_target_head(...)
def test_code_lines_beside_sums_targets(...)
def test_gate_beside_passes_when_reviewed_and_base_merged(...)
def test_gate_beside_fails_when_a_target_moved_after_review(...)
def test_gate_beside_fails_when_base_is_ahead(...)
def test_gate_beside_runs_each_distinct_full_verify_once(...):  # two targets, one command appending to a counter file -> one line
def test_gate_beside_missing_full_verify_fails_that_check(...)
def test_gate_beside_builds_ask_needs_approval(...)
def test_gate_in_repo_unchanged(...)  # an existing in-repo gate test, untouched, still passes
```

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Whole suite.** Expected rc=0.
- [ ] **Step 5: Commit** — `"Gate and panel: review and gate each product repo of a beside-layout item"`

---

### Task 6: Setup for the beside layout

**Files:**
- Modify: `tools/swfactory/setup.py` (`SetupAnswers`, `setup_project`, `_render_sw_factory_yaml`), `tools/swfactory/cli.py` (`_cmd_setup`, setup parser)
- Create: `templates/project/TAILORING.md`
- Test: `tools/tests/test_setup.py`

**Interfaces:**
- Produces: `SetupAnswers.layout: str = "in-repo"`, `SetupAnswers.records: str = RECORDS_FOLDER`; CLI `setup --layout {in-repo,beside} --records PATH`; `SetupResult` paths are absolute (the CLI prints them relative to the product root when they sit inside it, absolute otherwise).
- `TAILORING.md` template (exact text):

```markdown
# Tailoring

The project's saved departures from the factory's defaults. Skills read this file first; it, and the owner's word in chat, win over the skills.

Add one section per change:

## <what changes> (<YYYY-MM-DD>)

- **Instead of:** <the default>
- **Do:** <what this project does>
- **Why:** <the owner's reason>
```

Behaviour:
- `in-repo`: as today, plus `TAILORING.md` at the root (refused if it exists, like the other files).
- `beside`: `records_dir = (repo / answers.records)`. Refuse (`SetupError`) if `records_dir/sw-factory.yaml` exists or any file setup would create exists there; an existing empty folder is fine. Create it, `git init -q -b main` in it, write `sw-factory.yaml` (with `layout: beside` and `product_root` = `os.path.relpath(repo, records_dir)` in posix form), `REVIEW.md`, `TAILORING.md`, `sw-factory/work/`, `sw-factory/baseline/*.md`, `sw-factory/lessons.md` into it. If `repo` is a git repo, append `/<records relative to repo, posix>/` to the file `git rev-parse --git-path info/exclude` names (resolved against `repo`) unless the line is already there; that file is the only `updated` path. Write no factory section, no `.gitignore` line. `conflicts` still come from the product's `AGENTS.md`/`CLAUDE.md`. Rollback on failure covers the records folder too (remove what setup created; restore the exclude file).

- [ ] **Step 1: Write the failing tests**

```python
def test_beside_setup_writes_nothing_tracked_in_the_product(git_repo):
    before = (git_repo / "AGENTS.md").read_bytes()  # fixture writes an AGENTS.md with a rule line first
    result = setup_project(git_repo, SetupAnswers(..., layout="beside"))
    assert run_git(git_repo, "status", "--porcelain") == ""
    assert (git_repo / "AGENTS.md").read_bytes() == before and not (git_repo / ".gitignore").exists()
    assert (git_repo / ".sw-factory" / ".git").exists() and (git_repo / ".sw-factory" / "TAILORING.md").is_file()
    assert "/.sw-factory/" in exclude_file(git_repo).read_text().splitlines()
    assert find_project(git_repo).layout == "beside"
def test_beside_setup_reports_conflicts_from_the_product_rules(git_repo)
def test_beside_setup_accepts_an_empty_records_folder(git_repo)
def test_beside_setup_refuses_when_already_set_up(git_repo)  # SetupError, nothing changed
def test_beside_setup_finds_the_exclude_file_through_git(tmp_path)  # product is a worktree whose .git is a file
def test_beside_setup_does_not_repeat_the_exclude_line(git_repo)
def test_in_repo_setup_creates_tailoring(git_repo)
def test_beside_config_check_ok_after_setup(git_repo)  # check_config_report(records).errors == []
```

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Implement.** Update `setup_project`'s docstring: it runs `git init` and edits the exclude file in the beside layout, and nothing else in git.
- [ ] **Step 4: Whole suite.** Expected rc=0.
- [ ] **Step 5: Commit** — `"Setup: a beside layout that keeps every factory file out of the product"`

---

### Task 7: Reviewer sandbox check can be turned off

**Files:** Modify `tools/swfactory/adapters.py` (`_extra_codex_args`, `_stamp`, `run_invocation`), `tools/swfactory/cli.py` (`_cmd_role_run`); Test `tools/tests/test_adapters.py`

**Interfaces:**
- `_extra_codex_args(check: bool = True) -> list[str]` — with `check=False`, unbalanced quotes are still an error; refused options and keys are allowed.
- `run_invocation(inv, r, prompt_text, out_path, timeout_s=3600, sandbox_check: bool = True) -> RunResult`; the stamp gains `sandbox-check=off` when off.
- `role run` passes `load_project_config(...).sandbox_check` when `--project` is given; without `--project` the check is on.

- [ ] **Step 1: Failing tests:** `test_refused_arg_allowed_when_check_off` (stamp contains `sandbox-check=off`), `test_refused_arg_still_refused_by_default`, `test_unbalanced_quotes_refused_even_when_off`.
- [ ] **Step 2: Run to see them fail.** **Step 3: Implement.** **Step 4: Whole suite** (rc=0).
- [ ] **Step 5: Commit** — `"Adapters: a project setting can turn off the reviewer sandbox check"`

---

### Task 8: Skills — defaults, tailoring, only when asked

**Files:** Modify `skills/*/SKILL.md`, `skills/orchestrate/references/*.md`; Test `tools/tests/test_skills_lint.py`

**Interfaces:** the preamble text below is fixed copy; the lint tests read it from a constant `DEFAULTS_PREAMBLE` defined in the test file.

Preamble (exact; first paragraph after each skill's title):

```markdown
> **Defaults, not rules.** Everything in this skill is a default. Read the project's `TAILORING.md` first (it sits next to `sw-factory.yaml`); it and the owner's word in chat win over anything here. When the owner bends a step, do it, say so in one line and log it as a row of the item's `decisions.md`; if it looks worth repeating, ask once whether to keep it as the project's default. When you want to bend a step yourself, propose it in one line and keep to the default until the owner agrees.
```

- [ ] **Step 1: Failing lint tests**

```python
def test_every_skill_opens_with_the_defaults_preamble(): ...  # each skills/*/SKILL.md body, after its "# Title" line and a blank line, starts with DEFAULTS_PREAMBLE
def test_skill_descriptions_start_only_on_request(): ...  # no description contains "brings a bug" or "finds no sw-factory.yaml"; each says "when the owner asks"
```

- [ ] **Step 2: Run to see them fail.**
- [ ] **Step 3: Rewrite the skills**
  - Add the preamble to all six skills.
  - Reword each mandatory line in the categories of §5.1 as the default plus its reason (inventory: §9 of the spec; categories and examples: clean tree `orchestrate:29`, `task-loop:34`, `intake:57`, `setup-project:32`, `review-panel:32`; config must pass `orchestrate:31`, `setup-project:103`; approvals `orchestrate:97`, `references/checkpoints.md:7,44`, `references/hard-stops.md:9`; base branch `references/hard-stops.md:7,25`, `merge-gate:8,91`, `orchestrate:75,118`; hard stops `orchestrate:101`, `references/hard-stops.md:3,15-19`; panel integrity `review-panel:33,40,67,80,82`; trailers `orchestrate:117`; no edits while reviewing/testing `task-loop:57,104`, `review-panel:81`, `orchestrate:68`; binding checks `orchestrate:34,135-136`; verify discipline `task-loop:51`, `merge-gate:48`; rounds `task-loop:66`; one question per message `setup-project:16`, `intake:15`, `orchestrate:53`; plan rules `references/plan-rules.md:11-16`). Keep each reason; drop "never"/"must" where the line is a default.
  - `orchestrate` "Staying inside the factory" section: replace with the who-bends-what rules of §5.1 and the save-as-default question of §5.3.
  - Lessons (`orchestrate:72,76`): in the beside layout they go to `TAILORING.md` or `sw-factory/lessons.md` in the records home.
  - Descriptions: start only when the owner asks for the factory (§5.10). `setup-project` no longer starts because another skill found no `sw-factory.yaml`; that skill tells the owner instead.
- [ ] **Step 4: Whole suite** (rc=0; `test_skills_lint` and `test_no_product_names` pass).
- [ ] **Step 5: Commit** — `"Skills: defaults the owner can bend, a tailoring file, start only when asked"`

---

### Task 9: Skills — the beside layout

**Files:** Modify `skills/setup-project/SKILL.md`, `skills/intake/SKILL.md`, `skills/orchestrate/SKILL.md`, `skills/task-loop/SKILL.md`, `skills/review-panel/SKILL.md`, `skills/merge-gate/SKILL.md`, `prompts/tester-brief.md`, `templates/work/feature/plan.md`, `templates/work/epic/plan.md`; Test `tools/tests/test_skills_lint.py` (existing checks)

Each skill gets a short "In the beside layout" subsection where its procedure differs (§5.2–§5.7, §5.9). Several sessions may share one records home and one product checkout, so every records-home commit a skill makes names its paths (`git commit -m "…" -- <paths>`), never a bare `git commit` after `git add`; and `orchestrate` says in one line that sessions can run different items at once, each target holding one item at a time.
- [ ] **setup-project:** ask in-repo or beside (propose beside when the product is shared with people who don't use the factory); `sw-factory setup --layout beside`; no setup branch; the first commit is in the records home after approval; propose per-target settings later, at first use.
- [ ] **intake:** name the targets (paths from the product root, `.` for the root repo); first use of a target: look up its verify commands, base and design-note place, propose, ask once, offer to save under `targets:`; `sw-factory target start <ID> <PATH>` per target after the item opens; one item per target at a time; "Feature = one repository" is a default. Known failures are kept per target in the records home's `sw-factory/baseline/expected-failures.md`, under a `## <target path>` heading each. **Tweak lane:** in place on the target's current branch, show diff and check, commit with a plain message after the owner's OK, never push, log the tweak in the records home.
- [ ] **task-loop:** before every target commit run `sw-factory target check <ID> <PATH> --fix` and log any recovery; stray commits are shown to the owner, never cherry-picked without their OK. Target commits: plain message in the target's style, staged by path, never a submodule pointer in the root, no trailers. The vendor that wrote a task is read from the `Factory-Model` trailer of the records-home commit that logs it. Tester commit list: `base..HEAD` per target.
- [ ] **review-panel:** the diff for prompts is `sw-factory target diff <ID>`; the round's records commit is in the records home and does not move any target.
- [ ] **merge-gate:** `sw-factory gate <ID> --project <records>` runs per target; the owner merges each target branch into its base and pushes; afterwards `sw-factory target finish <ID> <PATH>` and, with the owner's OK, `--delete-branch`.
- [ ] **orchestrate + plan templates:** a Feature's last task writes the design note into each target's `design_notes` place (§5.6); the plan templates carry that line.
- [ ] **Run the whole suite** (rc=0), then **Commit** — `"Skills: run work items whose records sit beside the product"`

---

### Task 10: Docs, decisions and version 0.6.0

**Files:** `README.md`, `docs/guide/install.md`, `docs/guide/using-the-factory.md`, `docs/guide/reference.md`, `docs/decisions.md`, `docs/specs/2026-10-20-software-factory-design.md` (status line and §14 pointer only), `tools/swfactory/__init__.py`, `.claude-plugin/plugin.json`, `.codex-plugin/plugin.json`, `tools/tests/test_config.py` (the two `"0.5.0"` version assertions; find them with grep, since earlier tasks move the lines)

- [ ] **Step 1:** Version to `0.6.0` in the three version files; update the two version assertions; run them and see them pass.
- [ ] **Step 2:** Append decision rows F38–F47 (one line each, `Owner` or `Claude's call` as the spec marks them): F38 defaults not rules (supersedes F04's audience and "staying inside the factory"); F39 records beside the project; F40 tailoring file and the save-as-default question; F41 targets worked in place with the branch check; F42 the root repo is a target, never its submodule pointers; F43 plain product commits, trailers only in the records; F44 Feature design notes in the product; F45 the command warns on rule departures; F46 tweaks in place on the current branch; F47 skills start only when asked, hooks dropped from the roadmap. The last row says "Version 0.6.0 carries F38 to F47".
- [ ] **Step 3:** README: principles (defaults; records in or beside the project), "A project set up for the factory gets" (both layouts), roadmap step 7 removed. Install guide: "Upgrading from 0.5.0" (nothing required; beside layout is opt-in). Using-the-factory: a section on the beside layout and on tailoring. Reference: the `target` commands, new `setup`, `approve` and `gate` options, warnings.
- [ ] **Step 4: Whole suite** (rc=0, totals recorded) and `claude plugin validate .` (expect it to pass).
- [ ] **Step 5: Commit** — `"Docs: tailorable guidelines and the beside layout; version 0.6.0"`

---

### Task 11: Release to the owner's machine (owner-attended)

- [ ] **Step 1:** Ask the owner before pushing `main` (the plugin installs from GitHub). On a yes: `git push origin main`.
- [ ] **Step 2:** `sw-factory --version` prints `0.6.0`; `claude plugin marketplace update bsri-factory`, then `claude plugin update bsri-sw-factory@bsri-factory --scope local` from the first project's root; `claude plugin list` shows 0.6.0 there.
- [ ] **Step 3:** In a new session at the first project's root, the owner says "Set up this repository for the software factory, beside layout." The setup interview runs (§5.7). Check afterwards: `git status --porcelain` in the product prints nothing new, and `sw-factory config check --project .sw-factory` prints `config ok` (warnings allowed).
