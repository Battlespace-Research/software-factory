---
name: intake
description: "BSRI software factory: Size a new piece of work for the software factory and open its work item. Use only when the owner asks for the factory, such as 'run this through the factory' or 'triage this for the factory', asks to queue work for it, or when a Fix or Feature has to step up to a bigger track; a bug, change or idea that comes up in a project set up for the factory is not by itself a request. Takes a small adjustment the owner calls a tweak straight through (change, check, owner review, commit) with no work item; otherwise picks the Fix, Feature or Epic track by the factory's thresholds, creates the branch and work folder, writes and confirms a Fix ticket, then hands over to orchestrate."
---

# Intake

> **Defaults, not rules.** Everything in this skill is a default. Read the project's `TAILORING.md` first (it sits next to `sw-factory.yaml`); it and the owner's word in chat win over anything here. When the owner bends a step, do it, say so in one line and log it as a row of the item's `decisions.md`; if it looks worth repeating, ask once whether to keep it as the project's default. When you want to bend a step yourself, propose it in one line and keep to the default until the owner agrees.

Puts incoming work in the smallest track that fits, records why, and opens its work item: an id (`FIX-<n>`, `FEA-<n>`, `EPIC-<n>`), a branch and a folder under `sw-factory/work/`. A Fix leaves triage with a confirmed ticket; every item then goes to the `orchestrate` skill.

Uses skills: grilling, research

## Before you start

- The project is set up when `sw-factory.yaml` is at the repository root. If it is not, tell the owner and go no further: the commands below need it, and setting a project up (the `setup-project` skill) starts only when the owner asks for it.
- Ask the owner **one question per message**, in the grilling skill's style, so each answer can shape the next question.
- `<vendor>` below is `claude` in Claude Code and `openai` in Codex (CLI or the ChatGPT app).

## 1. Understand the work

Ask, one question at a time, until you can say: what is wrong or wanted, for whom, what "done" looks like, and what it touches. Use the research skill to get facts from the repository rather than asking the owner for them: which files and modules are involved, whether the work touches a shared contract, a schema or a file format, and roughly how many tasks it is. A quick look is enough; save no notes in the project before the work item exists, and do not design the solution yet.

## 2. Pick the track

Put the work in the **smallest track that fits** (design section 8.3):

| Track | Fits when the work is |
|---|---|
| **Tweak** | a small adjustment the owner wants made, not scrutinised: a setting, a config value, a wording or diagram change, a small script edit (section 2a) |
| **Fix** | one session, one task, and touches no shared contract, schema or file format |
| **Feature** | up to about five tasks, with no milestones, in one repository |
| **Epic** | anything bigger: needs milestones, more than about five tasks, or more than one repository |

A Fix that needs more than one session, more than one task, or a change to a shared contract, schema or file format is a Feature. A Feature that needs milestones, crosses repositories or outgrows about five tasks is an Epic. Touching a git submodule does not by itself make work an Epic.

Tell the owner the track and the reason in a sentence or two. The owner may choose another track; their choice, and why, becomes the recorded reason. When the work looks like a tweak but the owner has not said so, ask "tweak or work item?" rather than opening an item by default.

## 2a. A tweak

A tweak gets no id, branch, folder, ticket, review panel, tester, retro or merge gate. The owner's request is the go-ahead to make the change; their review is the one approval, and it comes before anything is committed.

1. **Scope it to the minimum.** Say in a line or two the smallest change that does what the owner asked. Anything more (docs, cleanups, extra checks) is offered separately, never folded in.
2. **Make the change** on the branch the owner is working on.
3. **Run the check that proves it:** the narrowest test, script or command that shows the change works (the quick verify command when the change touches product code). Keep its real output.
4. **Show the owner what changed:** the diff or a summary of it, and the check's output. Commit nothing yet.
5. **Wait for the owner's approval** in chat. If they ask for changes, make them and show again.
6. **Commit and push** once approved: commit only the tweak's files (`git commit -- <paths>`), with a plain subject and the `Factory-Role: implementer` trailer, and push that branch if a remote exists and the project's rules and `hard_stops` allow it; never push the base branch unless the owner says to. The owner's request and approval stay in chat; no approval record is written.

A tweak that turns out bigger (it needs design, more than one sitting, or touches a shared contract, schema or file format) stops before step 6: tell the owner and ask whether to open a work item for it.

## 3. Name it

- **Slug:** a short name for the branch and folder, 1 to 40 characters from `a-z`, `0-9` and `-` (for example `km-label`).
- **Title:** one line saying what the work is.

## 4. Open the work item

1. **Clean tree.** Start with `git status --porcelain --untracked-files=no` printing nothing, because the next command switches the checkout and uncommitted changes would go with it. If it lists files: commit work you made in this session where it belongs; for anything else, show the owner and ask rather than stashing, resetting or discarding it, since it may be someone else's work.
2. **See every id in use.** If `git remote` lists a remote, run `git fetch --all`, so ids on teammates' branches are seen.
3. **Branching** (`branching` in `sw-factory.yaml`):
   - `per-item`: the new branch is cut from the local base branch (`base_branch`). If that is behind its remote copy (`git rev-list --count <base>..origin/<base>` prints more than 0), tell the owner and ask whether they want it updated first; only the owner moves the base branch.
   - `single`: switch to the work branch named in `sw-factory.yaml` first. It holds one work item at a time: if an item there is not closed, ask the owner before opening another.
4. **Open it:** `sw-factory work new --track <fix|feature|epic> --slug <slug> --title "<title>"`. It allocates the id, creates (with `per-item`, switches to) the branch, copies the track's template files and commits them; it prints JSON with `id`, `branch` and `folder`.
5. **Record the reason:** `sw-factory work set-status <ID> --stage plan --state open --next "<next step>" --note "Triage: <track>, because <reason>"`. The next step is "write ticket.md" for a Fix, "short grill, then write intent.md" for a Feature, and "research and grill, then write intent.md and decisions.md" for an Epic.
6. **Commit it:** `sw-factory role resolve interviewer --host <vendor> --project .` gives `resolved.model` and `resolved.effort`; then `git add -- <folder>/progress.md` and `git commit -m "<ID>: triage as <track>" --trailer "Factory-Work: <ID>" --trailer "Factory-Role: interviewer" --trailer "Factory-Model: <model> (<effort>)"`. Keep your host's own co-author line if it adds one.
7. **Claim the id** by pushing the item's branch, under the factory's one push rule (section 8 of `../orchestrate/SKILL.md`): push only the work item's branch (or its lessons branch, after the merge), only when a remote exists, only if the project's rules and `hard_stops` allow it, and not the base branch, which the owner moves. First read `hard_stops` in `sw-factory.yaml` and `../orchestrate/references/hard-stops.md`; if a stop covers pushing (such as a project `no-push` id), do not push, and tell the owner. Otherwise: `git push -u origin <branch>` (with `per-item` branching `sw-factory/<ID>-<slug>`; with `single`, the work branch).

## 5. A Fix: write the ticket

1. Fill in `<folder>/ticket.md`:
   - **Problem:** what goes wrong, where, for whom; one short paragraph.
   - **Repro steps:** numbered steps that make it fail, and what you see against what you expect. Reproduce it yourself when you can, and say whether you did. The failing test is written from these steps.
   - **Acceptance criteria:** checkable statements that are true when the fix is done, including that a test which failed before the fix now passes. A criterion that needs another work item's delivery (a service, a data set, an image another item builds) names that item; while the Fix waits for it, its Status line says so (`sw-factory work set-status ... --state "waiting for <item>"`), so anyone can see why it has not closed (F32).
   - **Interfaces and clients:** when the fix changes how or where a service listens (its address, port, interfaces or protocol), or another interface others call, list every client that reaches it, discovered or configured, and say which are in scope (F32). Look in the repository for them rather than asking the owner. Otherwise write "None."
   - **Out of scope:** what the fix will not touch.
2. Commit it the same way as step 4.6, with the subject `<ID>: ticket`.
3. Ask the owner to confirm the repro steps and the acceptance criteria, following "Asking" in `../orchestrate/references/checkpoints.md` (artifact `ticket`, revision 1, stage `plan`; names such as `<staging>` are defined at the top of the orchestrate skill). Ask in auto mode as well: triage is a conversation with the owner, and wrong criteria give a wrong fix. If they change anything, revise, commit, and ask again; a ticket changed after its approval is approved again as revision 2, then 3.
4. When the owner confirms, record it exactly as "Recording an approval" in the same file says: their words, verbatim, through `sw-factory approve`. The next stage is `build` and the next step "T1: write the failing test from the repro steps".

If writing the ticket shows the work is bigger than a Fix, stop and step it up (below) before going on.

## 6. Hand over

Give the item to the `orchestrate` skill with its id: a Fix once its ticket is confirmed, a Feature or Epic straight after step 4.

If the owner wants the item queued rather than started (a Fix after its ticket is confirmed, while the owner is here), switch back to the branch you were on (`git switch <previous branch>`) and stop. With `per-item` branching the item's branch is its place in the queue.

## Stepping up

When the work outgrows its track (found here, or by `orchestrate`), tell the owner why and ask; stepping up changes the work's cost, so it is the owner's call, in auto mode too. With their agreement:

1. Commit any work on the old item, then open the new item at the bigger track (sections 3 and 4). Its triage note starts "Stepped up from <old ID>: <why>".
2. Carry forward what still holds: read the old files without switching, with `git show <old branch>:sw-factory/work/<old ID>-<old slug>/ticket.md` (or `intent.md`), and use them in the new item's intent, naming the old id. Commit.
3. Switch to the old item's branch, run `sw-factory work set-status <old ID> --stage close --state "stepped up" --next "none: continues as <new ID>" --note "Stepped up to <new ID>: <why>"`, commit, push it under the push rule (step 4.7), and switch back to the new item's branch. The old id is never reused, and no id is renumbered.
