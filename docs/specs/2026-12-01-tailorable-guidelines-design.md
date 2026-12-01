# Software Factory — Tailorable Guidelines and Records Kept Beside the Project

Status: approved by the owner 2026-12-01 ("Yes"). Nothing built yet. Project names and local paths generalized per F19.
Builds on: `docs/specs/2026-10-20-software-factory-design.md` (rev 2.4) and decisions F01–F37.

Items marked **[Claude's call]** were not discussed with the owner; they are proposals the owner can overturn. Everything else was decided with the owner in the 2026-11-30/12-01 conversation.

"The first project" below is the owner's first real project for this change: a large desktop product whose root repo tracks some code directly and has about 200 submodules (its UI, its kernel, its plugins). It is shared with a team that does not use the factory.

---

## 1. Intent

The factory is the owner's own experiment: a capability the owner is building and testing on their own work, to share once it has proved itself. It is not shared with anyone today. Its current process (stages, tracks, test-first task loop, cross-vendor reviews, tester, merge gate) is a good set of guidelines, but it is written and coded as rules that must be followed, and that gets in the way of finding out what works.

This change makes every rule a **default** that a project, or the owner in the moment, can bend, and lets the factory work on a project without leaving any factory files, records or commit lines in that project.

The first real use is the owner's work on the first project:
- The product's code changes, and the product documentation that goes with them, are checked into the product as normal work.
- Nothing that belongs to the factory is checked into the product: no `sw-factory.yaml`, `REVIEW.md`, `sw-factory/` folder, work items, reviews, approvals, factory section in `AGENTS.md`/`CLAUDE.md`, `.gitignore` line or `Factory-*` commit trailers.
- The factory is used only when the owner asks for it on a task.

## 2. What this supersedes

- **F04** (users are BSI teammates first): the owner is the user for now; sharing comes later, once it works.
- **"Work state is plain files in the project's own repo"** (README principles, design §6.2): records may also live beside the project (§5.2).
- **"A person signs off at every stage"** and **"Staying inside the factory"** (departures wait for the owner): these become defaults (§5.1).
- **Roadmap step 7** (hooks that enforce the rules) and design §14: dropped from the roadmap. Enforcement is the opposite of this change's direction; the parked notes stay as background only.

## 3. Goals

1. **Every rule is a default.** Each mandatory step in the skills and each refusal in the `sw-factory` command becomes a default with its reason. A project's saved tailoring, and the owner's word in chat, override any of them. Nothing is fixed.
2. **Bend it in chat, then keep what works.** When the owner says a step doesn't fit, the factory adapts for that work item and logs it. When the change looks worth repeating, it asks once whether to save it as the project's default.
3. **Records beside the project.** A project can keep all factory records in a separate folder that is its own small git repo, which the product repo never tracks (for the first project: `<product>/.sw-factory/`).
4. **Code in the repo that holds it.** A work item names the repo or repos it changes (for the first project: the root repo, one or more submodules, or both) and the factory works in each of them in its normal folder, on a local work branch.
5. **Product commits look like the product's own.** Plain messages in the product's style, with no factory trailers. The link between commits and work items lives in the records.
6. **Feature design notes are product documentation.** A Feature's approved design, condensed, is checked into the product repo it changes, in that repo's documentation.
7. **The command helps; it does not block.** Where `sw-factory` refuses today because of a rule, it warns and carries on. It still fails on genuine errors.
8. **Projects already set up keep working.** The in-repo layout of 0.5.0 stays supported unchanged, apart from rules becoming warnings.

## 4. Non-goals and anti-goals

**Non-goals (this change):** the Epic milestone tooling, the dashboard, Deploy and Maintain, sharing with teammates, hooks, a GitHub mirror, and porting existing in-repo projects to the beside-the-project layout.

**Anti-goals — failure even if it technically works:**
- Any factory file, record, section, `.gitignore` line or trailer lands in the product.
- The factory commits submodule pointer updates in the product's root repo (the product's automation owns those), or pushes anything to a product remote.
- The factory stops the owner's work to enforce its own process.
- Bending a step is harder than saying so in one sentence.
- An existing in-repo project (the owner has one) breaks.

## 5. The design

### 5.1 Defaults instead of rules

**Wording.** Every skill opens with the same short preamble: everything in it is a default; read the project's tailoring first (§5.3); the tailoring and the owner's word in chat win over the skill. Each mandatory line ("never", "must", "stop") is rewritten as the default plus its reason, so the reader can judge when to bend it. The categories to rework (inventory with line numbers: §9):
clean tree or stop; config must pass or stop; approvals only in the owner's words; never touch the base branch; hard stops; panel integrity; trailers on every commit; no edits while reviewers or the tester run; binding checks and departures; verify discipline; round limits; one question per message; plan rules.

**Who bends what. [Claude's call]**
- **The owner bends a step:** the factory does it at once, says so in one line and logs it as a row in the item's `decisions.md`. It never asks the owner to justify it.
- **The agent wants to bend a step:** it proposes the change in one line and carries on with the default until the owner agrees. It never waits for an answer it doesn't need. A departure that changes what is built, reviewed, tested or approved is always proposed, never taken silently.
- **Hard stops** stay as the default list of things to ask about first. A project's tailoring can remove or add any of them.

**Approvals** keep their current shape by default (the owner's exact words, recorded with the commit approved), since that is how the factory knows a checkpoint was passed. An approver not listed in the settings gets a warning, not a refusal.

### 5.2 Records beside the project ("records home")

A project chooses one of two layouts at setup:

| Layout | Where the records live | Who uses it |
|---|---|---|
| **in-repo** (today's layout, the default) | `sw-factory.yaml`, `REVIEW.md` and `sw-factory/` at the product repo's root, committed in the product repo | existing projects, teams sharing the factory |
| **beside** | a folder that is its own git repo, with the same layout inside it | the owner's first project |

**The records home is laid out exactly like an in-repo project** (`sw-factory.yaml`, `REVIEW.md`, `sw-factory/work/<ID>-<slug>/`, `sw-factory/baseline/`, `sw-factory/lessons.md`), plus `TAILORING.md` (§5.3). It is its own git repo, so every step still commits, approvals still name an exact commit, and the history is kept. The record-keeping code (work items, ids, Status lines, approvals, panel summaries) keeps working unchanged against that repo. **[Claude's call]**

- **For the first project:** `<product>/.sw-factory/`, listed in the product's local `.git/info/exclude` (already done on 2026-11-30), so the product never sees it.
- **Branching in the records home:** one branch (`main`). All work items live side by side in one tree; records are never merged anywhere. **[Claude's call]**
- **Commits in the records home** keep the factory's trailers: they are factory records, so the trailers do no harm there.
- **No remote** by default. The owner may add one to back the records up.
- **Finding the project:** the command walks up from the current folder as today, and in each folder looks for `sw-factory.yaml` and then for `.sw-factory/sw-factory.yaml`. The second marks a beside-layout project: the folder holding `.sw-factory` is the **project root** (the product) and `.sw-factory` is the **records repo**. Every command works from the product root, from inside the records home, and from inside any target's folder (§5.4). **[Claude's call]**
- **Lessons** from retros go to the records home only (`TAILORING.md` or `sw-factory/lessons.md`), never into the product's rule files. **[Claude's call]**
- **Baselines** of known failures are kept per target, in the records home. **[Claude's call]**

### 5.3 Tailoring

- **`TAILORING.md`** in the records home (in the repo root for the in-repo layout) holds the project's saved departures from the defaults, in plain language, one short section per change, each with its date and the owner's reason. Skills read it first, before anything else.
- **Settings the command needs** (verify commands, targets, branch names, builds) stay in `sw-factory.yaml`. `TAILORING.md` is for everything the skills do.
- **Saving a change:** when the owner bends a step and it looks worth repeating (it came up before, or the owner says "always" / "for this project"), the factory asks once: "Keep this as the project's default?" On a yes it writes the section to `TAILORING.md` (or the setting to `sw-factory.yaml`), commits it in the records home and says so. On a no it never asks about that change again in that item.
- **Undoing:** the owner says so, and the section is removed. History stays in git.

### 5.4 Targets: the repos a work item changes

In the beside layout, product code lives in **targets**: the git repos the work changes. For the first project a target is the root repo itself (it tracks real code directly: a shared library folder, installer files, the solution file, the root `README.md`) or any of its submodules (the UI, the kernel, the plugins). The owner's own recent changes include all three shapes: one submodule, the UI plus a plugin, and the shared library in the root.

- **`sw-factory.yaml` gains `targets:`**, a map keyed by the target's path from the project root (`.` for the root repo). Each entry holds that repo's own settings, all optional:
  - `base_branch` (default: the branch the remote's default, `origin/HEAD`, names);
  - `verify.quick` and `verify.full`;
  - `builds` (`allow` / `ask`);
  - `design_notes`: where Feature design notes go (§5.6).
  Project-level values are the fallback for any target that doesn't set its own. **[Claude's call]**
- **A new target is set up on first use.** When intake finds the work touches a repo not yet in `targets:`, it looks the values up in that repo (solution and test projects, CI files, existing documentation folders), proposes them and asks once, then offers to save them (§5.3).
- **A work item names its targets.** Intake records them in the work item (one entry per repo, with its branch, base and starting commit). Most items have one; two or more are allowed, without stepping up to Epic. "Feature = one repository" in intake's sizing becomes a default. **[Claude's call]**
- **Work happens in place** (owner's decision). In each target's normal folder, on a local work branch cut from the target's base. The first project builds and tests against its normal folders (plugins reference the UI project by a relative path, the UI's tests read plugin source from the plugins' folders, the app loads plugins from the UI's build output), so working in place is the only way a change spanning the UI and a plugin builds and tests as one. A separate working folder (git worktree) stays available as tailoring for a target where that matters less.
- **The branch check before every commit.** Something in the first project resets submodules to their recorded commit during sessions, leaving them on a detached HEAD. Before each commit in a target, the factory checks the target is still on the item's branch; if not, it switches back and brings over any commit made while detached (the owner's existing practice). It records each recovery in the item's log.
- **Clean before switching.** Before switching a target to the item's branch, its tracked files must be clean, ignoring submodule pointer changes in the root. If the owner has their own changes there, the factory asks; it never stashes or discards them.
- **One item per target at a time.** In place, a target has one branch checked out. A second item for the same target waits on its own branch (its place in the queue) until the first is merged or set aside.
- **The root repo is a target like any other** (owner's decision). The factory commits only the files the work changed there, staging them by path, and never commits a submodule pointer update.
- **Branch names in targets:** `sw-factory/<ID>-<slug>` by default; the prefix is a setting, so a project can use its own naming. Target branches are cut from the target's base and stay local.
- **The factory never pushes a target.** The owner merges each target branch into its base and pushes, and the product's own automation updates the root's submodule pointers as it does today.
- **After the merge,** the factory switches each target back to its base and, with the owner's OK, deletes the merged local branch.
- **Tweaks** (owner's decision). A tweak needs no work item and no branch: the factory makes the change in the target's folder on whatever branch is checked out (usually `main`), shows the diff and the check that proves it, and commits with a plain message once the owner approves. The owner pushes. The tweak is logged in the records home.

### 5.5 Product commits without trailers

- In a target, commits have plain messages in the target's own style: a short imperative subject. No `Factory-*` lines.
- **What the trailers did, and what replaces them:**
  - which commits belong to a work item (`paths.py` `commits_by_item`, used by the gate's own-files list, the F29 exemption and the single-branch size cap): in a target the item's commits are simply `base..branch` on its own branch, so no lookup is needed.
  - which vendor wrote a change (skills read `Factory-Model`): the records-home commit that logs the task carries the trailer, and the skills read it there.
  - provenance (role, model, effort): recorded in the records-home commit that logs the task, not in the product commit.
- The in-repo layout keeps its trailers unchanged.

### 5.6 Feature design notes in the product

- A Feature's approved spec, condensed into a design note (the why, the decisions that shape the code, and the approach; not the plan, the reviews or the approvals), is written into the target repo's documentation.
- **Where:** the target's `design_notes` setting. On first use the factory proposes a place from the repo's existing pattern (in the first project, some plugins use `Documentation/design/` and another repo uses `Documentation/Plans/<date>-<topic>/`) and asks, then offers to save it.
- **When:** as part of the Feature's last task, so it describes what was built, is reviewed with the code and lands in the same merge. **[Claude's call]**
- **Nothing else** from the records goes into the product: specs, plans, reviews, approvals, lessons and retros stay in the records home. The product's own documentation rules still apply as they do to any change (for the first project: a changelog entry for developer-facing work, and the docs pages a change affects).

### 5.7 Setup for the beside layout

`sw-factory setup` gains a way to choose the beside layout and the records folder. In that layout it:
- creates the records folder, runs `git init` there and writes the settings, `REVIEW.md`, `TAILORING.md` and the `sw-factory/` folders into it;
- adds the records folder to the project's local `.git/info/exclude`;
- writes nothing into the product repo: no `AGENTS.md`/`CLAUDE.md` section, no `.gitignore` line, no setup branch;
- still reads the product's own rules (`AGENTS.md`, `CLAUDE.md`) and proposes how to honour each one, recording the result in the records home's `sw-factory.yaml` and `REVIEW.md`;
- commits the records home's first commit after the owner approves.

For the first project the interview proposes, from what is known today:
- `builds: ask` at project level (its `AGENTS.md`: build the desktop solution only when instructed), with per-target values set as targets come up;
- an `always_flag` entry for "never change XML serialization" (its `AGENTS.md`);
- the changelog rule as a review item;
- hard stops: the defaults, plus "no push" (the owner pushes).

Because nothing is written into the product's `AGENTS.md`, a Claude Code session there learns about the factory only from the plugin's skills. That fits "only when the owner asks".

### 5.8 The command: warnings instead of refusals

Rules split into two kinds. **[Claude's call on the split]**
- **Genuine errors still fail:** a missing or unreadable file, YAML that doesn't parse, a value of the wrong type or outside its allowed choices, a git command that fails, a write that would overwrite or lose an existing record (an approval record that already exists, a setup file that already exists), a template marker that doesn't match.
- **Rule departures warn and carry on:**
  - `config check`: settings that depart from the defaults (no approvers, no verify command, a lens with no `when` rule, no lens from the other vendor, single branching without a work branch or with the base as its work branch). They print as warnings; the exit code is 0 unless there are errors. The same checks no longer make `work`, `approve` or `gate` exit 2.
  - `approve`: an approver not in the list is recorded with a warning.
  - `work new`: the single-branch guard warns.
  - `setup` on an already set-up project: refuses only because it would overwrite (an error), and says to edit the settings instead.
- **Verdicts are not refusals:** `gate` and `panel combine` keep their exit codes for FAIL, CHANGES and INCOMPLETE. They report; the merge-gate and review-panel skills put the result to the owner, who decides.
- **Reviewer sandbox** (`FACTORY_CODEX_ARGS`): the check that keeps reviewers read-only stays on by default; a project setting can turn it off, and every review run under it says so in its review file. **[Claude's call]**

### 5.9 The gate, panel and tester with targets

In the beside layout each check runs against the right repo:
- **Panel and prompts:** the diff is `git -C <target> diff <start>..<head>`, with no `sw-factory/work` exclusion needed. `<start>` and `<head>` per target are recorded in the records home. `code-lines` counts in the targets. The panel summary's `Commit:` line names each target's commit.
- **Tester:** runs the verify commands for the item's targets. Since the targets are in place, a combined check (the UI plus a plugin) sees both changes. Its commit list is `base..HEAD` in each target.
- **Gate:** each check per target (base merged in, the reviewed commit is the head, size under the cap, full verify), and "id unused" in the records home. The report is written to the records home.
- **Clean tree:** each target's tracked files (ignoring submodule pointers in the root) and the records home must be clean.

### 5.10 Only when asked

The plugin's skill descriptions are reworded so they start only when the owner asks for the factory ("run this through the factory", "triage this for the factory", "continue FIX-3"), not whenever a bug or idea comes up in a project that has the factory set up. **[Claude's call]**

## 6. Approaches considered

| Approach | What it is | Trade-off |
|---|---|---|
| **Tailoring layer (chosen)** | Keep the skills and command; reword every rule as a default; a tailoring file the skills read first; the command warns instead of refusing; add records beside the project, targets in other repos and plain product commits. | A moderate change across six skills and the command; keeps everything that works and the 813 tests that cover it. |
| Playbook rewrite | Skills become prose guidance; the command shrinks to helpers (roles, running the Codex reviewers). | The most flexible, but a bigger rewrite, and nothing checks the work except the agent. |
| Project-only overlay | Leave the factory as is; a file in the first project tells sessions where to deviate. | No factory change, but the command hard-codes in-repo paths and trailers, so it fights the project at every step, and nothing becomes shareable. |

The owner chose the tailoring layer.

## 7. Constraints

- **The installed command runs from this clone.** `sw-factory` is an editable install of `tools/`, so the working tree is what runs. The owner chose to make this change on `main` with no branch, so the installed command follows the work as it lands. The plugin is updated to the new version when the work is done.
- **Both layouts in one codebase.** The in-repo layout and its tests keep working; one of the owner's projects uses it.
- **`test_skills_lint`** checks every command and option the skills mention against `cli.py`, so skill and command changes land together. **`test_no_product_names`** keeps product names and local paths out of everything the factory ships and documents (F19).
- **First-project specifics:** submodules sit on a local branch (`main` tracking `origin/main`, in some older checkouts `pinned/main`); something resets them to the recorded commit mid-session; the root's submodule pointer updates are made by the product's CI automation, while people commit code to the root with plain messages; its `AGENTS.md` says not to create branches unless asked (the owner asked: per-item local branches are fine) and not to build the desktop solution unless instructed.
- **Version:** 0.6.0, recorded as decisions F38 onward.

## 8. Left to the builder

- Flag and key names (`setup` layout flag, `targets:` keys, branch-prefix setting, sandbox-check override), and the `TAILORING.md` section format.
- How the code separates the project root, the records repo and the targets (the inventory in §9 lists every place that assumes one repo).
- How the per-target branch, base, `<start>` and `<head>` are recorded in the records home.
- The merge commands the gate's summary offers for a target, and the steps that return a target to its base afterwards.
- The order of work and the test strategy, keeping every existing test passing.
- The doc updates: README principles, install guide, using-the-factory guide, command reference, and the F-rows in `docs/decisions.md`.

## 9. Where today's code assumes one repo (inventory, 2026-12-01)

All paths are relative to this repository; `sf` = `tools/swfactory`.

- **Finding the project:** `sf/tracks.py:31-40` walks up to the folder holding `sw-factory.yaml` and uses it as the git repo for every call. The prefix `sw-factory/work/` is compared with root-relative git output in `sf/mergegate.py:213,300,344`, `sf/paths.py:29,46` and `sf/workitems.py:96`. `approve` and `gate` take no `--project` option (`sf/cli.py:328,347`).
- **Work items:** `sf/workitems.py:217-266` (branch, copy templates, add, commit with trailer) and ids at `85-125` (refs plus `ls-tree` of the base).
- **Gate:** `sf/mergegate.py:463-496`. Reviewed commit at `191-271`, size cap at `300-331`, id unused at `342-372`, verify-full at `393-436` (`is_document` treats `sw-factory/` as documents, `sf/paths.py:25-29`).
- **Panel:** `REVIEW.md` from the root (`sf/cli.py:205`), `code_lines` (`sf/panel.py:73-91`), HEAD of the root as the commit (`sf/cli.py:177-187,253`), and the gate's default reviewed commit (`sf/panel.py:345-370`).
- **Skills:** the diff with `':(exclude)sw-factory/work'` (`skills/review-panel/SKILL.md:61,71-72`) and the rule that a round's commit touches only `sw-factory/work` (`:122`). The tester's commit list (`skills/task-loop/SKILL.md:98`).
- **Trailers:** written by `sf/workitems.py:262` and by the skills on every commit (`skills/orchestrate/SKILL.md:117` and others). Read back by `sf/paths.py:57-76` → `sf/mergegate.py:160-188,306-317`. The skills read `Factory-Model` (`skills/task-loop/SKILL.md:57`, `skills/orchestrate/SKILL.md:87`).
- **Setup writing into the product:** `sf/setup.py:24-26,133-160,260-277`. The skill's setup branch and merge: `skills/setup-project/SKILL.md:18,59,125-126`. Lessons into product rule files: `skills/orchestrate/SKILL.md:72,76`.
- **Refusals that become warnings:** config rules (`sf/config.py:401-434`, `sf/reviewmd.py:248-268`), approver check (`sf/approvals.py:105-113`), the single-branch guard (`sf/workitems.py:241-246`).
- **Size today:** 5,347 lines in `sf/`, 8,932 lines of tests with 813 test functions, 833 lines of skills.
