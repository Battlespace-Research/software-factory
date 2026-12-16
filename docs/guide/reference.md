# Command reference

The factory has two layers:

- **Skills** are what you use. You talk to Claude Code or Codex in your project, and a skill does the work step by step.
- **The `sw-factory` command** is what the skills use. It does the exact bookkeeping (ids, Status lines, approval records, review verdicts, the merge gate), so the results don't depend on a model's memory. You will run a few of its commands yourself; the rest are for the skills.

For a walkthrough, read [Using the factory](using-the-factory.md). For installing, read the [install guide](install.md).

## Skills

In Claude Code, type `/` and pick `bsri-sw-factory:<skill>`. In Codex, type `$` and pick `bsri-sw-factory:<skill>`. You can also just say what you want from the factory; the agent picks the skill. The skills start only when you ask for the factory, not whenever a bug or an idea comes up in a project that has it set up.

| Skill | What it does | When you use it |
|---|---|---|
| `setup-project` | Sets a project up once: interviews you one question at a time, writes `sw-factory.yaml`, `REVIEW.md` and `TAILORING.md`, settles conflicts with the project's own rules, checks both hosts, and commits once you approve: on a setup branch, or in the records home when the records sit beside the project | Once per project: *"Set up this repository for the software factory."* |
| `intake` | Sizes new work, proposes a track (or takes the one you name), opens the work item, and writes and confirms a Fix ticket | Each new bug, change or idea: *"Triage this for the factory: …"*, or *"Triage this as a Feature: …"* |
| `orchestrate` | Moves a work item through its track's stages, stops at checkpoints, records your approvals, writes the retro, and hands each task and the merge to the skills below | To start or resume a work item: *"Continue FEA-7."* |
| `task-loop` | Runs one task: failing test, fix, quick verify, review panel, fix rounds, tester, close | Called by `orchestrate`; you don't need to call it |
| `review-panel` | Runs the review lenses at the same time, at least one from the other vendor, and combines their verdicts. Three lenses get a reference skill's text inlined in their prompt as guidance: correctness `tdd`, maintainability `codebase-design`, spec `domain-modeling` (when the project has a `CONTEXT.md` or ADRs) | Called by the task loop |
| `merge-gate` | Brings the branch up to date, spot-checks an acceptance criterion, runs the gate, and gives you the merge | Called by `orchestrate` at the end |

## The `sw-factory` command

Every command takes `--help` for its full options. Commands that work on a project find it from the current folder: the nearest folder, at or above it, that holds `sw-factory.yaml`, or `.sw-factory/sw-factory.yaml` for a project whose records sit beside it. Most accept `--project PATH` to point elsewhere. In the beside layout, `work`, `target`, `approve` and `gate` find the records home from the product root, from inside the records home or from any target's folder; `config check`, `skills check`, `role resolve` and `role run` read the settings in the folder you give, so pass them `--project .sw-factory`.

A setting or an action that departs from the factory's defaults gives a `warning: …` line, and the command carries on: see [Warnings](#warnings).

### Commands you are likely to run yourself

| Command | What it does |
|---|---|
| `sw-factory --version` | Prints the installed version. |
| `sw-factory work status <ID>` | Shows where a work item stands: its stage, state, next step and last update. |
| `sw-factory skills check --host claude` | Checks that the third-party skills the factory's roles need are installed for Claude Code. Use `--host codex` for Codex. Exit 0 ready, 1 not ready. |
| `sw-factory config check --project .` | Checks the factory's role table and skills registry, and this project's `sw-factory.yaml` and `REVIEW.md`. Prints a `warning:` line for each setting that departs from the factory's defaults, then `config ok` (exit 0), or the problems that stop the settings loading (exit 1). In the beside layout: `--project .sw-factory`. |

### Setting up

| Command | What it does |
|---|---|
| `sw-factory setup --project NAME --verify-quick CMD --verify-full CMD --approver NAME` | Creates `sw-factory.yaml`, `REVIEW.md`, `TAILORING.md`, the `sw-factory/` folders and a factory section in `CLAUDE.md`/`AGENTS.md`, and prints JSON: the files `created` and `updated`, and the project rules that conflict with factory defaults (`conflicts`). Options: `--base`, `--branching per-item\|single`, `--work-branch`, `--builds allow\|ask`, `--mode review\|auto`, `--layout in-repo\|beside` (default `in-repo`) and `--records PATH`. With `--layout beside` it writes the same files into the records folder (`--records`, relative to the current folder; default `.sw-factory`), runs `git init` there (branch `main`), and adds that folder to the product's local exclude file, the only file it changes in the product. Keep the default folder: the other commands find the records from the product's folders only under that name. It never commits in the product, and it refuses (exit 2) when the project is already set up or a file it would create exists; edit the settings instead. The setup-project skill runs it for you. |

### Work items

| Command | What it does |
|---|---|
| `sw-factory work new --track fix --slug km-label --title "Range ring label shows m for km"` | Opens a work item: takes the next free id for the track (`FIX-`, `FEA-`, `EPIC-`), creates and switches to its branch, copies the track's files into `sw-factory/work/<ID>-<slug>/`, and commits. `--track` is `fix`, `feature` or `epic`. Prints JSON with `id`, `track`, `slug`, `title`, `branch`, `folder` and `warnings` (with `single` branching, opening an item off the work branch is a warning, not a refusal). In the beside layout it commits in the records home on its current branch and cuts no branch (`"branch": null`); it holds a lock there from taking the id to committing, so two sessions never take the same id, and waits up to 30 seconds for another session's lock. |
| `sw-factory work status <ID>` | Prints the work item's Status line as JSON. |
| `sw-factory work set-status <ID> --stage S --state S --next TEXT --note TEXT` | Rewrites the Status line and adds a note at the top of the log in `progress.md`. Doesn't commit. |

### Targets (beside layout)

A target is a product repo a work item changes, named by its path from the product root (`.` for the root repo, `plugins/radio` for a submodule). These commands switch targets to the item's branch in place and keep `targets.yaml` in the item's folder: each target's branch, base and start commit. They never commit, push, stash or discard anything in a target, and never switch a target that is on another item's branch. Each switch runs with `submodule.recurse=false`, so a switch of the root repo leaves its submodules where they are whatever your git config says. `<PATH>` is relative to the product root; an absolute path inside the product root is taken as its relative path, and a path outside it is refused (exit 2). Each takes `--project PATH`.

| Command | What it does |
|---|---|
| `sw-factory target start <ID> <PATH>` | Switches the target to the item's branch, `sw-factory/<ID>-<slug>` (the prefix is `branch_prefix`), cutting it from the target's base when it is new, and records it in `targets.yaml`; prints that entry as JSON. The base is the target's `base_branch`, else the branch `origin/HEAD` names, else the project's `base_branch`; a `base_branch` written `origin/<base>` is read as `<base>`. Refuses a target with uncommitted changes to tracked files (submodule pointers aside) unless `--allow-dirty`, which carries them over, and a target on another item's branch. |
| `sw-factory target check <ID> [<PATH>]` | Checks that each target (or the one named) is on the item's branch; prints JSON with `ok`, `on`, `detail` and `stray` per target. `stray` lists, as `<short sha> <subject>`, up to 20 commits on the HEAD the target was on that neither the branch nor any remote branch has: commits made while it was away from the branch, not teammates' commits a reset brought in. Exit 0 when all are, 1 otherwise. `--fix` switches a target that left the branch back to it; it leaves a target on another item's branch where it is. |
| `sw-factory target finish <ID> <PATH>` | Switches the target back to its base; prints JSON. `--delete-branch` also deletes the item's local branch, which git allows only once it is merged. |
| `sw-factory target diff <ID>` | Prints each target's diff from its start commit to HEAD, under a `### <path> (<start>..<head>)` line. |
| `sw-factory target list <ID>` | Prints the item's targets as JSON: path, branch, base, start and current `head`. |

### Approvals

| Command | What it does |
|---|---|
| `sw-factory approve <ID> <artifact> --rev R --quote-file FILE --approver NAME --commit SHA` | Records an owner's approval from their exact words (in a file, so the shell can't change them; `--quote` takes the text directly). Writes `approvals/<artifact>-rev<R>.md` and prints JSON with its `path` and any `warnings`: an approver not listed in `sw-factory.yaml` is recorded with a warning. Exit 0 recorded, 1 refused, for example over an empty quote, a bad revision or a record that already exists (it never overwrites one). Options: `--host`, `--session`, `--project`. In the beside layout `--commit` is the records-home commit that holds the approved revision. |

### Roles and reviews

| Command | What it does |
|---|---|
| `sw-factory role resolve <role> --host claude --author claude` | Shows which vendor, model and effort a role uses, and how it will run: in the main session, as a subagent, or as a headless command. `--host` and `--author` name a **vendor** here: `claude` or `openai`. `--fallback` shows the fallback binding. |
| `sw-factory role run <role> --host claude --author claude --prompt FILE --out FILE` | Runs a headless reviewer through `codex exec` or `claude -p` and writes its review, with a provenance line, to `--out`. Exit 0 written, 1 failed (try again with `--fallback`), 3 the role runs in the session or as a subagent instead. `--schema FILE` asks Codex for JSON. With `--project`, a project whose `sw-factory.yaml` says `review.sandbox_check: false` skips the check on `FACTORY_CODEX_ARGS` (below), and the review's stamp says `sandbox-check=off`. |
| `sw-factory prompt render TEMPLATE --set NAME=VALUE --out FILE` | Fills in a prompt template. `--from-review-md REVIEW.md --lens security` adds that lens's checklist and the nit cap. Refuses missing or unused values. `--set round=N` also fills the review prompts' round type: rounds 1 and 2 are full reviews, later rounds confirmation rounds (F24); `--full-review` makes any round of a lens prompt a full review (a merge-gate re-review). The correctness, maintainability and spec prompts also need `--reference-skill NAME --host claude` (or `--host codex`, the app): it inlines the installed skill NAME that `config/skills.yaml` registers for the lens (its `SKILL.md` and listed files, or its fallback's `SKILL.md`), searching only your user's skill folders, and prints `reference: NAME sha256:…`; when the skill is not installed, or with `--reference-skill none`, the prompt says none was available and it prints `reference: none`. The spec prompt also takes `--set domain_files=…`. |
| `sw-factory skills path codebase-design --host claude` | Prints the absolute path of an installed skill's `SKILL.md`, found where that app loads skills from (exit 0), or `none` when it is not installed (exit 1). `--host` is the app, `claude` or `codex`; `--project PATH` searches the project's own skill folders too, `--home PATH` another home folder. Handy to see which copy of a skill a host would use; the review panel inlines reference skills with `prompt render --reference-skill`. |
| `sw-factory panel lenses WORK_DIR --task T1 --round 2 [--fresh] [--surface] [--last-task] [--start SHA]` | Prints the lenses that review this round, one per line, then comment lines: `# whole change` for a lens that reviews the whole item, `# carried` for each whose earlier pass stands (from round 2, F22), `# not run` for each that `REVIEW.md`'s `when:` keeps off this task (F26). `--fresh`: no pass carries (a merge-gate re-review). `--surface`: the task touches a security surface; `--last-task`: it is the item's (or Epic milestone's) last task; `--start`: where the change starts, for a `code-lines>N` rule. `panel combine` takes the same three. In the beside layout, leave out `--start`: lines are counted in each target from the start `targets.yaml` records. |
| `sw-factory panel combine WORK_DIR --task T1 --round 1` | Reads the round's lens reviews and writes the panel summary `reviews/<task>-r<round>-panel.md`. Exit 0 PASS, 1 CHANGES, 2 INCOMPLETE (a lens is missing or unreadable). `--commit` names the reviewed commit (default HEAD; in the beside layout, each target's HEAD, written `<path>@<sha>, …` in the summary's `Commit:` line). |

### Merging

| Command | What it does |
|---|---|
| `sw-factory gate <ID> --spot-check "AC2: 25 km now reads 25.0 km"` | Runs the six merge-gate checks (base merged in, commit is the reviewed one with no uncommitted changes, size reported and within any configured limit, id unused on the base, full verify passes, spot check recorded) and writes `merge-gate.md`. Exit 0 PASS, 1 FAIL, 2 could not run. Options: `--reviewed-commit`, `--no-verify`, `--builds-approved` (needed when the project says `builds: ask`), and `--verified-by REPORT --verified-at SHA` to cite an earlier full run that passed on SHA instead of running it again, which the gate accepts only when the report is committed, shows that pass, and only documents changed since (F27). The reviewed commit defaults to the newest panel summary that passed, or that ended the last allowed round with its disposition written (F24); later commits that changed only the base's files (a merge of the base, F21), other work items' files or the project's rule files (`CLAUDE.md` and `AGENTS.md` in any folder, `REVIEW.md`, `TAILORING.md`, `sw-factory.yaml`, `sw-factory/`) do not fail it (F29). The `size-cap` check reports additions and deletions. Set `merge.size_cap` to a positive integer to enforce a limit on their sum. Omit it or set it to `null` for counts only. With `branching: single` the gate measures the item's own commits when identifiable. `--project` points at the project. It never merges; you do. In the beside layout the checks are per target: `base-merged <path>`, `reviewed-commit <path>` (the target is on the item's branch, its HEAD is its commit in the panel's `<path>@<sha>, …` value or later commits only took its base's files, F21, and its tracked files are clean; a target off the branch fails with the `sw-factory target check <ID> <PATH> --fix` that puts it back, and one on another item's branch, which `--fix` never moves, says to ask the owner which item goes first) and `size-cap <path>` for each target, then `records-clean` (no uncommitted tracked changes in the records home), `id-unused-on-base` (no other work folder in the records home has the id), `verify-full` (one check per distinct full verify command, `verify-full <paths>` when targets differ, each run once from the product root) and `spot-check`. `--reviewed-commit` then takes a `<path>@<sha>, …` value, and so does `--verified-at`, naming the commit the cited run tested in every target: the report cited with `--verified-by` must be in the records home and show a passing full run on those commits, and in each target that commit must be an ancestor of HEAD with only documents changed since (F27, per target). |

### Review groups

One group is one task with numbered steps, one panel and one independent tester. The lead prepares a selection, runs the checks and records the outcome. Both `efficiency` commands support either layout, take `--project PATH`, print JSON on success and exit 2 on invalid input. They never run the commands in the input.

For example, a change to `price.py` and `tax.py` has steps T1.1 and T1.2. Save this as `sw-factory/work/FEA-1-orders/efficiency/T1-r1-input.json` in the records home. Replace the example paths and commands with approved ones. The example assumes a single root target, tests at the root and an approver named Alex.

```json
{
  "task": "T1",
  "risk": {"complexity": "low", "impact": "medium", "shared": false},
  "parts": [
    {"name": "T1.1", "paths": ["price.py"], "checks": [{"target": ".", "command": "pytest test_price.py"}]},
    {"name": "T1.2", "paths": ["tax.py"], "checks": [{"target": ".", "command": "pytest test_tax.py"}]}
  ],
  "focus": [
    {"paths": ["price.py"], "checks": [{"target": ".", "command": "pytest test_price.py"}]},
    {"paths": ["tax.py"], "checks": [{"target": ".", "command": "pytest test_tax.py"}]}
  ],
  "quick_decision": "D03",
  "parallel": false
}
```

Use `quick_decision` only after explicit owner approval. Record the decision in this item's `decisions.md`, with the configured approver, exact decision text and actual reason. For example, an approved row could read

```text
| D03 | 2026-12-01 | Alex: use focused checks for FEA-1 | Approved both step checks when coverage is complete. | |
```

From the records home run

```sh
sw-factory efficiency plan FEA-1 --input sw-factory/work/FEA-1-orders/efficiency/T1-r1-input.json
```

- **Level.** One low-complexity, low-impact part without a shared contract is lightweight. High risk on either axis or uncertain risk data calls for comprehensive checks across components and an explicit decision about splitting independent risks. Other groups, including this example, are standard. Existing tracks, approvals and extra project requirements still apply.
- **Scope.** The first group starts at the recorded target starts or, in-project without a map, the merge base with the configured base branch. For each subsequent group supply `base` mapping every target to its previous accepted 40-hex commit. Check continuity. Coverage includes commits, staged and working changes, deletes, both rename paths and nonignored untracked files. Work records are excluded and nested targets checked separately. Use case-sensitive product-relative slash paths. A `*` can span directories.
- **Selection.** Check both the part and focus matches for each path. Clear `focus` if unsure. Gaps, including a missing part or unavailable history, retain quick checks for all targets. Complete coverage without a valid current decision retains quick for changed targets. Run matched focus checks, required quick checks and every step's acceptance checks in that order. Run each exact command once per listed target, in that target's directory. In the example with both changes and active permission, expect just the two pytest commands. Inspect the reasons and add any extra required checks in the plan.
- **Schedule.** Expect serial review then testing. Set `parallel` to true only for isolated jobs with separate outputs and private temporary directories. The host starts the jobs. The CLI only reports the schedule.

For a practice run, change only `parallel` in a copy of the example. The schedule should change and the two commands should stay the same. An extra unmapped product file should restore quick and flag a gap. Keep the group open until both jobs pass and the captured inputs, output and covered checks match. A stale selection, uncovered change, failing tester or missing review all prevent closure.

Save the JSON output as `efficiency/T1-r1-plan.json` beside the input. Freeze the approved plan, selection and clean target commits for each review round. Give both jobs the full diff, step IDs and criteria. Before closing, follow [the group comparison](../../skills/task-loop/SKILL.md#review-groups). A successful selection alone cannot close a task.

The JSON result identifies the task, level, reasons, parts and schedule. The `base` and `heads` maps name target revisions, with `null` for unknown revisions. The `coverage` entry for each file lists matched part names and zero-based focus indexes. Inspect `gaps` before dispatch. Each entry in `checks` preserves all the reasons for running that command in its target. The first check above is

```json
{"target": ".", "command": "pytest test_price.py", "reasons": ["focus 0", "T1.1"]}
```

### Review findings

Use the raw reports from one group and round. For example, from the records home run

```sh
sw-factory efficiency findings correctness=sw-factory/work/FEA-1-orders/reviews/T1-r1-correctness.md maintainability=sw-factory/work/FEA-1-orders/reviews/T1-r1-maintainability.md
```

Read `reviews` for every verdict, including CHANGES without findings. Identical locations and summaries after whitespace normalization share an entry with all source evidence and any disagreement. Blank locations stay separate. Read `blocking` first for blockers and binding majors. Advisory blockers remain marked advisory. `recommended` contains advisory majors and minors, and `informational` contains nits. Check near matches by hand. The original panel decides the verdict and the owner chooses follow-ups.

### Reusing a passing full suite

By default the final gate runs a fresh suite. To request reuse, declare every relevant external input under `efficiency.environment` in `sw-factory.yaml`. Use nonsecret labels with nonblank version strings and update them whenever those inputs change. For example

```yaml
efficiency:
  environment:
    runtime: "3.12.8"
    dependencies: "orders-lock-v4"
    database: "16.4"
```

Use the flag on the first run and on subsequent requests. Supply your own observed spot check.

```sh
sw-factory gate FEA-1 --reuse-full --spot-check "Checked that the receipt shows the expected tax"
```

A fresh full pass with stable clean inputs can save `full-verification.md` and `full-verification.json` in the item folder even when another gate check fails. A repeat can cite that original report only for the identical item, project and targets, commits, commands, rules, factory code, host, interpreter and declared environment. Even a records-only commit changes the target HEAD when records share the product repository. Review, permissions including build approval, target checks and spot checks still apply.

Missing or unusable declarations and missing, damaged or mismatched evidence require fresh verification. Dirty inputs including nonignored untracked files prevent saving and reuse. A change during the check requires a stable rerun. Every fresh run retires prior credit before starting. If unsure of any external version, omit the flag. The flag is incompatible with `--no-verify`, manual citation and `--milestone`.

## Warnings

Where a rule of the factory used to make a command refuse, the command now prints `warning: <text>` and carries on, because every rule is a default the project can bend:

- `config check` (on stdout, before `config ok`): no `approvers`, no `verify.quick` or `verify.full`, `branching: single` with no `work_branch` or with the base branch as the work branch, every lens of a track behind a `when:` rule in `REVIEW.md`, no lens from the other vendor that runs on every task.
- `work new`, `approve` and `gate` (on stderr): the warnings about `sw-factory.yaml`, so they no longer exit 2 over those settings. `work new` also warns when it opens an item off the `single` work branch, and `approve` when the approver is not listed. `work new` and `approve` list their warnings under `warnings` in their JSON.

A genuine error still fails: a missing or unreadable file, YAML that does not parse, a value of the wrong type or outside its choices, a git command that fails, and a write that would overwrite a record. Verdicts keep their exit codes: `gate` 1 on FAIL, `panel combine` 1 on CHANGES and 2 on INCOMPLETE.

## Project settings

Setup writes every key of `sw-factory.yaml` with its default and a comment saying what it does. These are the keys for the two layouts and the reviewer sandbox check:

| Key | Default | What it does |
|---|---|---|
| `layout` | `in-repo` | `in-repo`: the factory's files are in the project's repo. `beside`: they are in a records home, a git repo of its own that the product never tracks. |
| `product_root` | `..` | In the beside layout, where the product is, relative to the records home. |
| `branch_prefix` | `sw-factory/` | In the beside layout, what an item's branch in a target starts with; it must end in `/`. |
| `targets` | `{}` | In the beside layout, each product repo's own settings, keyed by its path from the product root (`.` for the root repo): `base_branch`, `verify` (`quick`, `full`), `builds` and `design_notes` (where a Feature's design note goes in that repo). All optional; the project's values are the fallback. |
| `review.sandbox_check` | `true` | `false` turns off the check that refuses `FACTORY_CODEX_ARGS` options which would change a reviewer's sandbox, approvals, output file or working folder. Every review run under it says `sandbox-check=off` in its stamp. |

## Two meanings of `--host`

`sw-factory skills check --host`, `sw-factory skills path --host` and `sw-factory prompt render --host` name the **app** you run: `claude` (Claude Code) or `codex`. For `sw-factory role resolve` and `sw-factory role run`, `--host` and `--author` name the **vendor**: `claude` or `openai`. In a Codex session, that means `skills check --host codex` but `role resolve --host openai`.

Each `sw-factory role run tester` command gives the tester and its child processes a fresh folder under the system temporary directory. If the tester cannot write there, set the temporary directory to a writable location before starting the factory. It sets `TEMP`, `TMP` and `TMPDIR` there and appends a private pytest `cache_dir` override to `PYTEST_ADDOPTS`. Other pytest options stay in effect. The factory removes the folder after each attempt. If the operating system prevents cleanup, a warning gives the retained folder path. Save any test reports you need outside that folder.

## Environment variables

| Variable | What it does |
|---|---|
| `FACTORY_HOME` | Where the factory's files are (`config/`, `prompts/`, `templates/`). Needed only if `sw-factory` can't find them from its install. |
| `FACTORY_SKILL_PATHS` | Extra folders to search for installed skills, separated like `PATH`. |
| `FACTORY_CODEX_ARGS` | Extra arguments added to every `codex exec` run, for example `-c windows.sandbox="unelevated"` when Codex's elevated Windows sandbox fails. Anything that would change a reviewer's sandbox, approvals, output file or working folder is refused, unless the project sets `review.sandbox_check: false`. |

## Team profiles

Leave out `orchestration` to keep the original workflow. Even an empty mapping opts in.
The lead can dispatch code reviewers, document reviewers and a command tester
with or without ownership. Render prompts to separate files outside
the product and records folders. Keep reviewers independent.
Document approval requires the current document panel. The gate rechecks the latest task panel before verification and before saving the report. An explicit reviewed commit must match the panel. For multiple targets supply the complete map. Use report mode to see what the provider confirms. Prompt rendering enforces external
staging. Dispatch refuses any review brief inside the product or records folders.

Use `sw-factory role freeze --item FEA-1 --artifact T2 --round 1 --host openai --author openai`
to save the required categories and reviewers before assigning work. Supply
`--surface`, `--last-task` and `--start COMMIT` when the review rules call for them.
A lead's first `role run` can also freeze a round. Run each due reviewer separately.
Combine results with `sw-factory panel combine WORK_FOLDER --task T2 --round 1`.
Check the verdict line. Exit 2 means incomplete or invalid input. Exit 1 with
CHANGES means the review requires changes. A refused action also exits 1 and
prints a diagnostic without a verdict. Exit 0 means pass.
Receipts live in `assignments/<artifact>/reports/` and earlier attempts in
its `archive/` folder. The operating system releases each slot lock on exit.
Persistent lock files under the common Git folder in `sw-factory/slots/` are
normal. Leave them in place so simultaneous attempts lock the same file.
After a crash, follow session recovery and start a new attempt. The separate
`r<N>/<role>--<reviewer>/` folders hold numbered execution records in report mode.
Re-running one vote archives its earlier attempt and removes its credit.
A replacement vote must still address each open finding by its original ID,
including findings from an earlier attempt in the same round.
A missing peer takes precedence over objections. A reviewer assigned only to the
first round must resolve any blocking findings before leaving the review.
Use `--fresh` when freezing a round to repeat every due category.

For orchestrated specs and plans, use a positive whole number or two positive
parts with no leading zeros. For example, 2.10 follows 2.9 and differs from 2.1.
To repair a misplaced revision, move `Status: rev 2.10` to the first line
(use your document's actual revision), or directly below a single `# Title`
with at most one empty line between them. Use the same value at freeze,
dispatch, combine and approval. Updating status on that line preserves the
review. If the revision or reviewed content changed, start a fresh round.
Previously saved approvals remain readable. A round frozen with a different
digest under an older version must be reviewed again.

An owner may accept outstanding objections only for the latest complete
final-round CHANGES. Save the reasons in `reviews/disposition-<artifact>-r<N>.md`.
In decisions.md give the decision a unique ID, name a configured approver and
write the exact decision cell `<approver>: accept unresolved <artifact> r<N> <digest>`
with a reason in the next column. Use the text printed by combine. The digest
identifies the exact summary. Pass `--accept-unresolved D01` (using the actual ID)
with the separate ordinary approval. The exception does not apply to a missing
vote, an earlier round, PASS, a superseded decision or a legacy project.
The approval preserves the original CHANGES verdict, document, revision, round,
decision ID, digest and the path to `reviews/accepted/<digest>.md`. This copy
retains the objections even when the live panel is regenerated.

For code, use `gate --accept-unresolved D01` with the usual work ID and
spot check. With orchestration, `--reviewed-commit` must match the latest task
and round, including every target. An older PASS cannot substitute for that
review. The gate saves the same exception fields under `## Owner exception`,
using the commit or commit map the reviewers saw. Full verification can
still fail. If the review or decision changes during verification, check the
latest panel and run the gate again.

For a document use `--artifact spec --revision 1` or `--artifact plan --revision 1`
when freezing and dispatching. A Feature requires reviewer B. An Epic requires A
and B. Include the assigned peers for each role. Use the same revision when
combining, for example `sw-factory panel combine WORK_FOLDER --document spec --revision 1 --round 1`.
Only the initial Status line may change without a new review. The approval
command checks the saved summary against the actual reports, document and
roster. A changed revision, missing peer or incomplete result blocks approval.
At the round limit a CHANGES verdict still requires a written disposition and
explicit owner acceptance of the exact summary. Save the printed decision text
under the owner's name with a reason and pass `--accept-unresolved DECISION`.
This never grants approval by itself.

The lead can grant one frozen assignment with
`sw-factory session register FEA-1 --worker helper --assignment T2:r1:lens-correctness:primary`.
Set the worker's session and returned run in its environment. From the records root
the worker can then run this example with its own prepared brief.

```text
sw-factory role run lens-correctness --item FEA-1 --artifact T2 --round 1 --reviewer primary --host openai --prompt ../brief.md --out sw-factory/work/FEA-1-example/reviews/T2-r1-correctness.md
```

The reviewer defaults to `primary`. For a peer named `second`, replace the reviewer
ID and use `T2-r1-correctness--second.md` in the item's reviews folder.
Run `sw-factory session unregister FEA-1 --worker helper` when the worker finishes.
For native jobs the lead uses `session begin FEA-1 --assignment KEY` and the matching
`session end FEA-1 --assignment KEY` after the job stops. Ending a job records
that it has stopped, even if its inputs changed. It grants no review credit.
The optional boolean `ownership` defaults to false. The optional `verification` mode
accepts `off` (default), `report` or `required`. The optional `failure_review` names
a read-only role and has no default. Required verification blocks acquisition until direct evidence is available.
A profile uses the app name `codex` or `claude`. Role commands use the vendor name
`openai` or `claude`. Try this read-only command from either project layout.

```console
sw-factory role preview --host openai --author openai --track feature --round 1
```

The JSON lists roles, peers, conditional lens rules, evidence sources and gaps.
A preview creates no records and proves no execution. Use `--track fix`, `feature`
or `epic`. Use `--project` to select a records directory or its settings file.

In each profile, `lead` has `model` and `effort`. Defaults come from the role table,
then project overrides, then the lead binding, then profile `roles` overrides.
Without an explicit lead, the author's binding supplies the shared default for main
roles. They must agree. Under `reviewers`, use the role name and a list of extra
reviewers. For each, give a unique lowercase `id` starting with a letter (letters,
digits and hyphens, at most 32 characters, excluding `primary`), `provider`
(openai, claude or gemini), `model`, `effort` and `rounds` (first or all).
Choose distinct provider and model pairs for a given role.

`sw-factory role resolve lens-correctness --item FEA-1 --artifact T2 --host claude`
looks up a saved assignment. A task, spec or plan retains its author and review
policy after a handoff. Assignments live in `assignments/<artifact>/r<N>.json`
in the work folder. For older work, the factory checks the task's implementer or
document author's commit trailers. If attribution is unclear, record the owner's
decision naming the artifact and responsible vendor in decisions.md. For example, use
the decision text `Owner: author T2 openai` with the configured approver's name
and a reason. Add `--author openai --decision D1` to the contextual resolve command
if D1 is that decision. Existing assignments ignore new profile defaults unless
an owner explicitly authorizes a new roster. Policy changes
also need an owner decision for a new round. Use a unique decision ID, write
the approver's name followed by a colon in the Decision column, and give a reason
in the Why column. For a roster change use the exact text the refusal supplies,
for example `Owner: change roster T2 r2 DIGEST`. The digest binds the old
assignment and proposed team, categories and selection rules. Obtain the owner's
decision on that specific change. Cite the decision ID when freezing the new
round. Preserve the original rounds.

## Multi-machine coordination

With `coordination: {remote: origin}` in the project configuration, `work new`
reserves a unique number remotely. After one authorized `sw-factory coordination init`,
use `sw-factory coordination status` to see claims across clones. Managed
sessions use `session acquire` with `--machine` and optional repeatable
`--resource`. Custom launchers use `coordination acquire`, `check` and
`release`. See [setup, handoff and recovery](multi-machine.md) before enabling.

## Lead sessions

Set `orchestration.ownership: true` to require one local lead per work item.
Use `sw-factory session status FEA-1` to see the lead or last transfer. Use
`--project` with the same records folder from each checkout when using separate records.
A lead claims an unowned item with `sw-factory session acquire FEA-1 --host codex --session SESSION`.
Use `claude` for Claude Code. Supply the actual session identifier and keep the returned
run ID. Every protected command in that session needs `SW_FACTORY_SESSION` and
`SW_FACTORY_RUN` set to that pair. Run `sw-factory session check FEA-1` before acting.

Finish with `sw-factory session release FEA-1 --note "Next step and pending decisions"`.
Check the transfer against the branch, revisions, pending work, changes and approvals.
Only changes to the item, its approvals, pending work or target state pause the next
acquisition. Other branches and unrelated records commits are visible for comparison.
Inspect the differences and resolve them. To acknowledge a legitimate change, repeat
the acquisition with `--accept-handoff PRIOR_RUN --note "What changed and why"`.
The previous snapshot and the acknowledgment are retained. A missing target during
crash recovery is recorded as an error. Restore the target before acquiring again.
Sessions never expire.
After a crash, verify all work has stopped and get the owner's confirmation before
`sw-factory session recover FEA-1 --expected-run RUN --owner-confirmed --drained --note "Reason"`.
A stale recovery cannot remove the new owner. Commands return JSON on success (0).
Refusals use exit 1 and invalid input or state uses 2, with the reason on stderr.
Successful session responses include `action`, `item`, `owner`, `workers`, `jobs` and
`transfer`. An unowned item has a null owner. The latest transfer includes the previous
owner, note, timestamp and snapshot. Acquisition returns `run` and check returns
`identity` and any assignment. Status is available to observers without credentials.

### Checking model and effort

Use `orchestration.verification` to choose how the factory treats missing evidence.
The default `off` preserves existing stamps. In `report` mode unknown fields are
allowed and mismatches are refused. In `required` mode both fields must be
independently verified before the factory credits the work. No available
provider currently confirms both. Preview lists missing fields before
dispatch. The factory never switches modes automatically.

With ownership on, acquire and check the session before work. Without
ownership set `SW_FACTORY_HOST` and `SW_FACTORY_SESSION` for the actual lead
in report mode, including commands that do not have a host argument.
The factory checks that lead again before publication. Status, release
and recovery remain available when a check refuses further work.

For command roles the factory captures observations directly. A Claude
success with a session ID and one modelUsage key identifies a model.
Multiple models leave it unknown. Codex exec supplies a thread ID for
correlation only. Neither provides effort. An explicit fallback starts
another attempt and retains both requested bindings.

Set `SW_FACTORY_LEAD_METADATA` to a local JSON file with the same four fields
described below to relay the lead's host observation. The factory reads it during
acquisition and guarded commands. Compare discrepancies on standard error and
the stored lead observations. The acquisition record keeps the first sample.
Guarded operations retain sanitized observations in `sw-factory/lead-evidence/<ID>/`
under the records repository's Git common directory. Relayed fields never count
as direct proof. Keep separate sessions for all native votes in one panel.

For host-managed reviews in off or report mode, freeze the round first.
Use a distinct native reviewer on its own host. Gemini always requires agy.
In off mode omit `--metadata`. The start and finish still bind the report to its
assignment without collecting model evidence. With
ownership enabled, begin the native job, then issue these commands around
the host's work. Use the actual session ID for the reviewer. Save the
unchanged reply at the assigned review path before finish. End the native
job after it stops, even if the result was rejected.

```console
sw-factory role evidence FEA-1 --assignment T2:r1:lens-correctness:primary --phase start --session SESSION
sw-factory role evidence FEA-1 --assignment T2:r1:lens-correctness:primary --phase finish --session SESSION --metadata FILE
```

Optional metadata is a minimal JSON object containing `thread_id`, `model`,
`reasoningEffort` and a timezone-qualified `observed_at` timestamp.
Relay only those fields from the host's thread details. A relayed value is
unverified. Differences appear separately in discrepancies. Never include
transcripts or credentials. Review the requested and observed fields in
`assignments/<artifact>/r<N>/<role>--<reviewer>/attempt-<number>.json`.
The panel rechecks the latest attempt and output digest before crediting a vote.

If a host reviewer stops without a reply, use `--phase finish --failed` with
the same assignment and session before ending the job. No reply is required.
Retry with a fresh start. For a failed publication use a new attempt,
even when the provider completed. A closed attempt with no matching
report and receipt cannot earn a vote. If the attempt history is damaged,
stop and restore the matching original records from version control before
retrying. Never fill in a missing record by hand.

Version 1 records store the assignment digest, reviewer, session, run,
attempt number, token, timestamps, source and output digest. The primary
request and actual request may differ on an explicit fallback. Compare
`requested` with `observed`. A null observed field means unknown. The
`allowed` flag describes the evidence decision only. A separate receipt
and matching report are still required.

### Resume a stopped reviewer command

In report mode with ownership off, the original lead may retry the command
normally or switch to a host reviewer from the same provider. First confirm
the command has stopped. The option records that confirmation and never
stops a process. Use the token printed by the blocked start, the same
assignment and a separate reviewer session.

```text
sw-factory role evidence FEA-9 --assignment spec:r1:doc-reviewer-b:second --phase start --session independent --replace-stopped-command <token>
```

If interrupted before the handoff completes, retry with the same token,
lead, reviewer session and arguments. If the receipt already shows the new token
from the host reservation, the handoff has completed. Continue with
`--phase finish` for that same reviewer session. Do not reuse the old token. The
original command is recorded as failed. Only the replacement can submit
a result. This option cannot replace a host attempt or a tester, cannot
be used on finish or with `--failed`, and cannot change the reviewed work.

### Optional Gemini peer

Use `provider: gemini` only in a profile's reviewer list. Supply an explicit
reviewer ID, model, effort and rounds. Use the exact model ID from the
approved local installation. This peer cannot lead, implement, test or
replace a missing reviewer. It never runs by default.

Render a separate external Markdown brief. Include only the authorized
inputs needed by this reviewer. Exclude other current answers. Dispatch
with the peer's `--reviewer` ID. Do not supply a schema or fallback.
The adapter requires agy 1.5.30 and runs one print request in plan mode
with sandboxing, slash commands disabled and a 600-second limit. It stages
only review.md in a new temporary folder outside the checkout. There is
no repository context in that folder.

Missing tools, a different version, refusal, invalid verdicts and timeouts
leave the required vote incomplete. Retry only after the cause is resolved.
Both observed model and effort remain unknown even on success. Report mode
can credit a valid result. Required mode cannot.

### Running the independent tester

After a task review, resolve the task's saved tester. The lead starts a command
tester from the product root with the paths for that layout. Use a fresh external
brief and the next unused report number. For example, in an in-repo project run

```console
sw-factory role resolve tester --item FEA-1 --artifact T1 --host claude
sw-factory role run tester --item FEA-1 --artifact T1 --round 1 --attempt 1 --host claude --prompt ../tester.md --out sw-factory/work/FEA-1-sample/reviews/T1-tester-1.md
```

The frozen role survives handoff. The command tester returns the whole report in
its reply. The factory checks the job and checkout again before saving it. A
successful dispatch can deliver a failing test. Check the first line for
`RESULT: PASS`, `RESULT: FAIL` or `RESULT: INCOMPLETE`. In report mode the
tester evidence lives under `assignments/T1/r1/tester--tester-1/`. It has no
panel vote. Never substitute a native reply for a command-only assignment.

For a native tester on the matching host, reserve a job with the current
assignment before spawning the tester. For example, `T1:r1:tester:tester-1`
identifies T1, round one and report one. Use a separate tester session and
save its reply in external staging. Start and finish the attempt in both off
and report modes. With ownership off, omit begin and end and identify the
actual lead with `SW_FACTORY_HOST` and `SW_FACTORY_SESSION`.

```console
sw-factory session begin FEA-1 --assignment T1:r1:tester:tester-1
sw-factory role evidence FEA-1 --assignment T1:r1:tester:tester-1 --phase start --session TESTER
sw-factory role evidence FEA-1 --assignment T1:r1:tester:tester-1 --phase finish --session TESTER --reply ../report.md
sw-factory session end FEA-1 --assignment T1:r1:tester:tester-1
```

On a failed check include `RESULT: FAIL`, a separate `EXIT CODE: 7` line using
the actual nonzero code, the original command output and each failed ID in
the tester reply. Repeat the code and output for each failed command. Use the
first nonzero exit code for assessment. The original report retains every code.
If validation fails, correct a native reply before finishing or close it with
`--failed`. A malformed command reply is kept at the reported temporary path
for diagnosis and cannot count as a valid result. If the worker stops without a reply, finish with `--failed`
in place of `--reply`. End the job after it stops. An active job blocks release.

## Independent failure assessment

A project opts in by naming a read-only reviewer. This example uses a role that
runs on the other vendor relative to the saved implementer. It need not have a
vote on the task's review panel.

```yaml
project: demo
approvers: [owner]
orchestration:
  ownership: true
  verification: report
  failure_review: lens-correctness
```

Use the lead session for protected commands. If ownership is off, report mode
still needs `SW_FACTORY_HOST` and `SW_FACTORY_SESSION`. A lead without direct
verification cannot dispatch in required mode. Use `--project` to identify the
project or records home in either layout.

Capture the actual command when you run it. The last option, `--check`,
takes the executable and its arguments. It runs from the product root and
returns the check's own exit code. Read `exit_code` from the JSON on stdout.
A refusal or command error has no capture JSON. This distinguishes it from a
check that exits 1 or 2. Capture runs an executable with arguments. For a
configured shell command pass its existing shell explicitly, for example
`--check sh -c "build && test-app"` on Unix or `--check cmd.exe /d /c "npm test"`
on Windows. Keep generated reports in external or ignored folders. If a
check changes product files, including new untracked files, the factory
cannot attribute it to the original checkout. Keep a separate raw log for
diagnosis in that case. A quick example follows.

```console
sw-factory assessment capture FEA-1 --task T1 --kind quick --attempt 1 --result sw-factory/work/FEA-1-sample/reviews/T1-quick-1.log --check python -m pytest -q
```

A capture records the commits, uncommitted product changes, result path,
log digest, exit code and failed IDs. The runner can emit `FAILED test_a`,
`FAIL: test_a` or `ERROR test_a`. For other formats have the check write a
UTF-8 JSON array of all failed IDs to `SW_FACTORY_FAILURES_FILE`. This inventory
is authoritative. With neither IDs nor an inventory, the check's kind is
the failed stage. Use a `test_id` reference to the captured `checks/<stem>.json`
inventory when the log lacks that ID. Choose a
new attempt number and a new .log or .txt path for each check. Request an
assessment before editing or committing product code. An old log alone cannot
establish the tested revision.

Both tester paths save the original failed report and its reported exit code.
A failed full gate automatically captures all failed commands in one attempt
and prints the log path, first nonzero exit code and complete ID list. For
distinct command groups keep the supplied ID prefix such as `group1::test_a`.
The log retains each group's target names, output and exit code. A failed
Epic milestone run with `--milestone 1` uses `gate-m1`. Supply the number
of the latest reviewed milestone for a full run with failure assessment.
Omit the option for the final gate, including the final merge of an Epic.
When no individual IDs appear the stage is `acceptance` or `verify-full`.
Use the actual report or log in the request. Request assessment before
retrying. A newer failed attempt supersedes the earlier one.
Use the saved assignment of the implementing task and the actual implementer's
session. For a quick failure before review round one, use `--author openai` or
`--author claude` with the implementing vendor. Name the log
`<task>-quick-<attempt>.log`. If prior work has mixed or unknown authorship,
record the owner's decision in decisions.md and supply `--decision D1` with
the actual decision ID. The factory saves the author and team in
`assignments/<task>/implementation.json`. The first panel still uses round one. Supply the original nonzero exit code and repeat `--failed` once for each
failed test or stage. The lead must enumerate the failures in the log. The factory
requires the complete captured inventory in the request and the answer.

```console
sw-factory assessment request FEA-1 --task T1 --kind acceptance --attempt 1 --result sw-factory/work/FEA-1-sample/reviews/T1-tester-1.md --exit-code 1 --failed test_a --failed test_b --implementer-session SESSION
sw-factory assessment run FEA-1 --task T1 --kind acceptance --attempt 1
sw-factory assessment record FEA-1 --task T1 --kind acceptance --attempt 1 --input FILE
sw-factory assessment pending FEA-1
```

Replace FILE with the exact `input` path returned by `run`. For a quick check,
use `--kind quick`. For full verification, use `--kind full --task gate`, or
`--task gate-m1` at the first Epic milestone. Add `--assignment-task T1` or
`--assignment-task M1-T1` on the full request to identify the implementing task.
Use records-relative paths for `--result` and `--baseline`. The default baseline
is `sw-factory/baseline/expected-failures.md` if it exists. To cite a saved result
on a base revision, supply `--baseline PATH --base-commit SHA` together. The file
must identify that full commit on a separate `Base commit SHA` line and
explicitly mark the cited ID as failed. The base must be in the applicable
target's history at or before its recorded start or common base. With several
targets, identify the one tested by the baseline with `--baseline-target PATH`.

The reviewer returns one entry per failure. Each cites a supplied file by test ID
or an inclusive, one-based line range. Each includes an explanation and next action.
Use `regression` for evidence connecting the change to the failure, `unrelated`
for a matching baseline or demonstrated lack of impact, `environment` for observed
infrastructure trouble, and `inconclusive` for insufficient or conflicting evidence.

The factory adds the tested commits and reviewer identity. Recording returns the
`assessment` path under `reviews/<task>-<kind>-<attempt>-assessment.json`. Request, run, record and pending
return JSON on success (0). A refusal (1) or command error (2) reports
the reason on stderr. A rejected answer stays pending. Check the cause before
asking a fresh session to assess that same log. The original result, baseline,
retry rules, approval and gate verdict remain unchanged.

Keep the managed files together and never edit them by hand. For a stem such as
`T1-quick-1`, `checks/<stem>.json` records the original check. Under `reviews/`,
retain the result, `<stem>-failure.json` for the request, `<stem>-dispatch.json`
for the invocation receipt, `<stem>-proposal.json` for the answer and
`<stem>-assessment.json` for the recorded decision. Keep the corresponding
`<digest>-reviewer-session.json` claim, which prevents session reuse, and the
assignment's execution evidence. Missing or modified records can make an answer
pending again. Pending includes a captured failure awaiting a request and omits
superseded failed attempts.
