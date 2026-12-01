---
name: setup-project
description: "BSRI software factory: Set up a project repository for the BSRI software factory, once per project. Use only when the owner asks to install, set up or onboard the factory in a repo; another factory skill that finds the project not set up tells the owner instead of starting this one. Interviews the owner, runs the setup command, settles conflicts with the project's own rules, drafts review rules, checks skills on both hosts, and commits only after the owner approves."
---

# Setup project

> **Defaults, not rules.** Everything in this skill is a default. Read the project's `TAILORING.md` first (it sits next to `sw-factory.yaml`); it and the owner's word in chat win over anything here. When the owner bends a step, do it, say so in one line and log it as a row of the item's `decisions.md`; if it looks worth repeating, ask once whether to keep it as the project's default. When you want to bend a step yourself, propose it in one line and keep to the default until the owner agrees.

Sets a project up for the factory: `sw-factory.yaml`, `REVIEW.md`, `TAILORING.md` (the project's saved departures from the defaults, empty at first), the `sw-factory/` folders and a short factory section in `CLAUDE.md`/`AGENTS.md`. It runs once per project, on its own branch, and nothing is committed until the owner has reviewed the result and approved it in chat. In the beside layout the same files go in a git repo of their own and nothing goes into the product: "In the beside layout", at the end, says where the steps differ.

The project's own rules win over factory defaults. Every conflict is shown to the owner and settled in `sw-factory.yaml`; the owner approving `sw-factory.yaml` is the explicit request such rules ask for.

Uses skills: grilling

## Rules for the whole skill

- Ask the owner **one question per message**, in the grilling skill's style, so each answer can shape the next question, and offer your proposed answer with each question (and where in the repo it came from), so the owner can simply confirm.
- Commit only after the owner approves: setup's files decide how the factory treats the project. Don't push to or merge into the base branch: the owner merges the setup.
- Change no existing project file except through `sw-factory setup` (it appends the factory section and a `.gitignore` entry). You edit only files setup creates: `sw-factory.yaml`, `REVIEW.md`, `sw-factory/baseline/expected-failures.md` and `sw-factory/baseline/flaky-tests.md`.
- Don't stash, reset or discard anyone's changes: they may be someone else's work. Don't enter a credential or install anything: those are the owner's to do (the `credentials` and `installers-admin` hard stops).

Two names below depend on the host you run in:

| Placeholder | Claude Code | Codex (CLI or the ChatGPT app) |
|---|---|---|
| `<host>` (for `sw-factory skills check`) | `claude` | `codex` |
| `<vendor>` (for `sw-factory role …`) | `claude` | `openai` |

## 1. Check the starting point

1. Run `sw-factory --version`. If the command is not found, stop: the owner installs the CLI first (`pip install -e <factory checkout>/tools`, as the factory's install guide says).
2. Work from the repository root (`git rev-parse --show-toplevel`). If `sw-factory.yaml` is already there, or `.sw-factory/sw-factory.yaml` (a project set up in the beside layout), the project is set up: run `sw-factory config check --project .` (`--project .sw-factory` for the beside one), report the result, and stop. Changes after setup are edits to `sw-factory.yaml` agreed with the owner, never a second setup.
3. Start from a clean tree: `git status --porcelain --untracked-files=no` prints nothing, so setup's branch and commit hold only setup's files. If it lists files, show them to the owner and ask what to do; they commit or set aside their own work.

## 2. Read the project's rules

Read `AGENTS.md` and `CLAUDE.md` at the root (and the files they point to), `CONTRIBUTING.md`, the README's build and test sections, and the CI workflow files. Note:

- how the project builds and runs its tests: candidates for the quick and full verify commands;
- rules about branches, builds, commits, pushes and merges;
- rules a change must never break (for example "never change XML serialization"): candidates for `always_flag` in `REVIEW.md` and for project hard stops;
- the base branch: when there is a remote, `git symbolic-ref --short refs/remotes/origin/HEAD` prints `origin/<base>`; otherwise ask.

## 3. Interview the owner

One question per message, in this order. Explain each setting in a sentence when the owner may not know it.

1. **Layout.** `in-repo` (the factory's settings and records live in this repo and are committed with it; the default) or `beside` (they live in a git repo of their own, `.sw-factory/` in the product folder, which the product never tracks, so nothing of the factory lands in the product). Propose `beside` when the product is shared with people who don't use the factory. With `beside`, follow "In the beside layout" below from here on.
2. **Quick verify command.** Builds and tests what one task touched; run at every task; must fit a Fix inside one session; exits non-zero on failure and prints totals.
3. **Full verify command.** The whole build and test suite; run once per work item at the merge gate, and at Epic milestone demos (a task's tester runs the quick verify and the task's own acceptance check). Tests the owner already knows to be flaky go in `sw-factory/baseline/flaky-tests.md`, each with the Fix item that will make it reliable. Its exit code is the verdict. Ask whether the full suite passes on the base branch today. If it does not, each known failure goes in `sw-factory/baseline/expected-failures.md` (with the base commit where it fails and why), and the command must exit 0 when only those fail; agree with the owner how (often a small wrapper script the owner adds).
4. **Approvers.** Who may approve a checkpoint in chat, written exactly as each name will be used; default: the owner.
5. **Branching.** `per-item` (one branch `sw-factory/<ID>-<slug>` per work item; the default) or `single` (all work on one branch the owner names, by default not the base branch, one item at a time; for projects whose rules forbid extra branches).
6. **Build policy.** `allow` (the factory runs the full build when the plan says so) or `ask` (it asks the owner before each full run; for projects whose rules restrict builds).
7. **CI, if the project has it** (optional; F36). Which pushes should run CI: every push, or only some by track (for example `[skip ci]` on tweaks, Fixes, task closes and document-only commits, and CI on the push that closes a Feature or Epic). Record the owner's choice as a comment line in the settled block at the top of `sw-factory.yaml` (section 6), such as `#   CI: [skip ci] on tweaks, Fixes, task closes and documents; CI when a Feature or Epic closes`; with no answer, every push runs CI as before.
8. **The remaining defaults, in one confirmation.** The project's name, the base branch, and the mode: `review` (stop for the owner at intent, spec, plan, each milestone demo and the merge; the default) or `auto` (write a note and carry on; hard stops still halt).

## 4. Choose the branch

Setup's files go on a branch of their own, so the owner reviews them before they reach the base branch.

- If the project's rules allow branches, cut `sw-factory/setup` from the base branch: `git switch -c sw-factory/setup <base>`, and tell the owner.
- If the rules forbid or restrict extra branches, ask the owner first which branch setup goes on (often the work branch they named; not the base branch itself, so they can review setup before it reaches the base), and switch to it.

## 5. Run setup

Run, from the repository root, quoting each value for your shell:

`sw-factory setup --project "<name>" --verify-quick "<quick command>" --verify-full "<full command>" --approver "<name>" --base <base> --branching <per-item|single> --builds <allow|ask> --mode <review|auto>`

Repeat `--approver` once per approver. With `single` branching add `--work-branch <branch>`.

- Exit 0 prints JSON: `created`, `updated` and `conflicts`. Exit 2 means setup refused and wrote nothing; the reason is on stderr. Fix the cause and run it again.
- Open `sw-factory.yaml` and check that `verify.quick`, `verify.full` and `approvers` hold exactly what the owner said. If your shell changed a value (quotes, `$`, `%`), correct it in the file.
- To change an answer later, edit `sw-factory.yaml`; running setup a second time refuses, since it would overwrite the files it made.

## 6. Settle every conflict

`conflicts` lists the lines of `AGENTS.md`/`CLAUDE.md` that look like rules a factory default would break, each as `<file>:<line>: <text>`. Take them one at a time: quote the rule, say which default it meets, propose a settlement, and ask. Typical settlements:

| The project's rule says | Settle it with |
|---|---|
| no extra branches | `branching: single` and `work_branch: <the branch the owner names>` |
| do not build (unless instructed) | `builds: ask` |
| commit straight to main | `branching: single` with a separate `work_branch` that the owner merges into the base branch. Don't offer the base branch itself as the work branch: by default the factory doesn't commit on, push to or merge into it, and `sw-factory config check` warns about it. |
| never push | add a project hard stop, such as `- no-push  # AGENTS.md:12: never push; the owner pushes` |
| (a line that only looks like a conflict) | "not a conflict", with the reason |

Record every settlement in `sw-factory.yaml`: change the keys it affects, and add one comment line per conflict to a block at the top of the file:

```text
# Settled at setup with <approver>, <date>:
#   AGENTS.md:12 "never push" -> hard stop no-push; the owner pushes
```

## 7. Draft the review rules and the project's hard stops

Present each draft to the owner (one at a time) and apply their changes.

- **`always_flag`** in the front matter of `REVIEW.md` (setup writes `always_flag: []`): one entry per project rule a reviewer must flag every time a change breaks it, as a short sentence citing its source, for example `"Never change XML serialization (AGENTS.md:27)"`. Only rules about the product and its changes belong here, not rules about how agents work.
- **`ignore`** in `REVIEW.md` and **`merge.generated`** in `sw-factory.yaml`: glob patterns of generated files, if the repo has any.
- **`hard_stops`** in `sw-factory.yaml`: keep the nine defaults unless the owner removes one on purpose; add a project id, with a comment saying what it covers, for each project rule that must halt the factory before the action (for example `- xml-serialization  # AGENTS.md:27: never change XML serialization`).

## 8. Check

1. `sw-factory config check --project .` prints `config ok` when the settings load. Fix each error it lists (with the owner, when the fix is a decision) and run it again: every later command reads these settings. Show the owner each `warning:` line: a departure from the factory's defaults, which the owner may keep.
2. Run both, whichever host you are in: `sw-factory skills check --host claude --project .` and `sw-factory skills check --host codex --project .`. Report to the owner what each says: skills present, skills missing (with the fallback for each, and whether that fallback is installed), and interactive skills bound to unattended roles. Missing skills do not stop setup; the owner installs them (the factory's install guide lists them), not you: what goes on the owner's machine is their call.

## 9. Owner review and commit

1. Show the owner the result: `git status`, the full text of `sw-factory.yaml` and `REVIEW.md`, the diff of each updated file (`git diff`), the settled conflicts and both readiness results.
2. Ask: "Do you approve this setup for commit?" Wait for an explicit yes. If they ask for changes, make them and show the result again. A conditional yes ("yes, but …") is a request for changes.
3. Get your provenance: `sw-factory role resolve interviewer --host <vendor> --project .` prints `resolved.model` and `resolved.effort`.
4. Write the commit message with your file-writing tool (never through the shell, which can change quotes, `$`, `%` and line breaks) to `<home>/.sw-factory/staging/<project>/setup-commit.txt`, where `<home>` is your home folder written out in full:

   ```text
   Set up the software factory

   Approved by <approver> in chat:

   > <the owner's message, word for word, one "> " line per line they wrote>

   Factory-Role: interviewer
   Factory-Model: <model> (<effort>)
   ```

   Add your host's own co-author line at the end if it uses one.
5. Stage only what setup made and what you edited: `git add -- sw-factory.yaml REVIEW.md TAILORING.md sw-factory` plus each of `CLAUDE.md`, `AGENTS.md` and `.gitignore` that setup listed as created or updated. Check `git status` shows nothing else staged, then `git commit -F <the message file>` and delete the message file.
6. Push the setup branch only if the owner asks (not the base branch, which the owner moves). With `per-item` branching, tell the owner to merge it into the base branch before the first work item is triaged: work-item branches are cut from the base branch and need `sw-factory.yaml` there.

## In the beside layout

With the layout `beside`, setup writes every factory file into a records folder that is its own git repo, with one branch, `main`, and no remote. It adds that folder to the product's local exclude file and writes nothing else into the product: no `CLAUDE.md`/`AGENTS.md` section, no `.gitignore` line, no branch. `<records>` below is that folder. Where the steps above differ:

- **Keep the default folder,** `.sw-factory/` in the product root: the commands find the records from the product's folders only under that name.
- **No clean tree and no setup branch** (section 1, step 3 and section 4): setup commits nothing in the product, so the owner's uncommitted changes there can stay.
- **The interview** (section 3): leave out branching (every work item gets a local branch in each product repo it changes) and CI (the factory pushes nothing in this layout). The verify commands, base branch and build policy you ask for are the project's fallbacks. Don't ask about each product repo now: intake proposes a repo's own settings (`targets:` in `sw-factory.yaml`) the first time a work item changes it. A product rule against extra branches still goes to the owner (section 6): this layout needs one local branch per work item in each repo it changes, which the owner merges.
- **Run setup** (section 5) with `--layout beside` added and `--branching` and `--work-branch` left out. `created` lists the records folder's files; `updated` lists only the exclude file.
- **Settle and check** (sections 6 to 8) in the records folder's `sw-factory.yaml` and `REVIEW.md`. Wherever a step passes `--project .`, pass `--project <records>`.
- **Commit** (section 9) in the records folder, once the owner approves. Show them `git -C <records> status`, and `git status` in the product, which lists nothing new. Then `git -C <records> add -- sw-factory.yaml REVIEW.md TAILORING.md sw-factory` and `git -C <records> commit -F <the message file> -- sw-factory.yaml REVIEW.md TAILORING.md sw-factory`, with the same message. Nothing is pushed or merged: work items open on the records folder's `main`.
