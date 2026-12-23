---
name: merge-gate
description: "BSRI software factory: The software factory's last check before the owner merges a work item, or an Epic milestone, into the base branch. Brings the work branch up to date with the base (re-reviewing when that changed it), commits everything, spot-checks one acceptance criterion, runs sw-factory gate, and hands the owner a summary with the merge command; the owner merges. Use when orchestrate reaches the merge, or when the owner asks whether a factory work item is ready to merge."
---

# Merge gate

> **Defaults, not rules.** Everything in this skill is a default. Read the project's `TAILORING.md` first (it sits next to `sw-factory.yaml`); it and the owner's word in chat win over anything here. When the owner bends a step, do it, say so in one line and log it as a row of the item's `decisions.md`; if it looks worth repeating, ask once whether to keep it as the project's default. When you want to bend a step yourself, propose it in one line and keep to the default until the owner agrees.

## Projects with orchestration enabled

Check the latest task's assignment, complete vote receipts and combined
summary. The gate repeats the check before verification and before saving
its report. An explicit `--reviewed-commit` must match the saved panel and
name every target when the item has a target map. Missing or changed
reports require another review. If the last round ended in CHANGES, retain
the disposition and original verdict. Only after the owner explicitly accepts
that exact summary, record the printed decision text with the approver and
reason and pass `--accept-unresolved <decision>`. This cannot waive INCOMPLETE.
The owner retains the merge decision.

Checks that what the owner is about to merge is what was reviewed and tested, that it is up to date with the base branch and within any project-defined size limit, that the full verify passes, and that one acceptance criterion holds when checked by hand. `sw-factory gate` runs six checks and writes `<work>/merge-gate.md`. You prepare the branch for it, give it the spot-check, and report. **The owner merges**: you don't merge into or push to the base branch (the `main-branch` hard stop), in auto mode too, so what reaches the base stays the owner's call.

A project in the beside layout keeps its records in a git repo of their own and changes the product's repos in place: "In the beside layout", at the end, says where this skill differs.

Uses skills: verification-before-completion

## Names used below

Names such as `<ID>`, `<work>`, `<branch>` and `<vendor>` mean what the table at the top of the orchestrate skill (`../orchestrate/SKILL.md`) says. Also:

| Name | Meaning |
|---|---|
| `<base>` | `base_branch` in `sw-factory.yaml` |
| `<base ref>` | `origin/<base>` when that ref exists, otherwise the local `<base>`: the ref the gate compares with |
| `<last task>` | the last task in plan order that this merge carries (a Fix's `T1`; for an Epic milestone, its last task) |

Run every command from the repository root. Commits follow orchestrate section 8, as the implementer: `Factory-Work: <ID>`, `Factory-Role: implementer`, and the model and effort from `sw-factory role resolve implementer --host <vendor> --project .`; a review round's commits name its task instead (`Factory-Work: <ID>/<task>`).

## 1. Check the work is ready

1. You are on `<branch>`. Read `sw-factory work status <ID>` and note its `stage` and `next`. If `next` contains `then the merge gate`, a re-review (section 2, step 4) was interrupted: finish it first with the task-loop skill, which resumes it and sends a PASS back here, then start this section again.
2. Every task this merge carries is ticked in `plan.md` (a Fix: the criteria in `ticket.md`), and each has a panel summary that closed its review (`<work>/reviews/<task>-r<N>-panel.md`: first line `VERDICT: PASS`, or `VERDICT: CHANGES` in the last allowed round with its disposition written and its unresolved findings in `follow-ups.md`, F24) and, except in a Fix or a documents-only task, a tester report `<work>/reviews/<task>-tester-<try>.md` that starts `RESULT: PASS`. For an Epic milestone, its demo checkpoint is passed (approved, or noted in auto mode). If anything is missing, go back to orchestrate.

## 2. Bring the branch up to date with the base

This comes before the final review round, because merging the base after the review has passed changes the commit the review covered.

1. If `git remote` lists `origin`, run `git fetch origin`. The gate reads `<base ref>` without fetching, so it sees what you fetched now.
2. `git merge-base --is-ancestor <base ref> HEAD` exits 0 when the branch already contains the base: go to section 3.
3. Otherwise merge it in: `git merge --no-commit <base ref>` (a merge, never a rebase). Resolve any conflict keeping the intent of both sides; a resolution that needs a decision outside the work's scope goes to the owner. Run `verify.quick` from `sw-factory.yaml` and paste its totals, then commit the merge with the factory trailers: `git commit -m "<ID>: merge <base ref>" --trailer "Factory-Work: <ID>" --trailer "Factory-Role: implementer" --trailer "Factory-Model: <model> (<effort>)"`.
4. If the merge only took the base's files, the last passing review still covers the work, and no round is needed: go to section 3. That holds when every file `git diff --name-only <the reviewed commit> HEAD -- . ':(exclude)sw-factory/work'` lists is in neither `git diff --name-only <base ref> HEAD` (HEAD's copy is the base's) nor `git diff --name-only $(git merge-base <base ref> <the reviewed commit>) <the reviewed commit>` (a file the work changes); the gate's `reviewed-commit` check applies the same rule (F21). Otherwise the merge changed what was reviewed, and the last passing review no longer covers HEAD. Run one more review round of `<last task>`, with `<N>` one above that task's highest round, so the reviewers see the whole item's change on top of the updated base:
   1. **Record the re-review's start.** `<base sha>` is the full SHA that `git rev-parse <base ref>` prints. Run `sw-factory work set-status <ID> --stage <the stage from section 1> --state "<last task> re-review" --next "<last task>: review round <N> (review-panel), then the merge gate (merge-gate section 3)" --note "<last task> started at <base sha> (merge-gate re-review)"` and commit it. That log entry tells the task-loop skill, and any session that resumes the round, that it starts at `<base sha>` and belongs to the merge gate.
   2. **Run the round:** sections 3 and 4 of the task-loop skill for `<last task>`, round `<N>`, with `<start>` = `<base sha>`; the review panel runs it with `--fresh`, `--last-task` and `--full-review`: every lens the track's rules allow, reviewing the whole change (review-panel section 1, F22, F26). On CHANGES, answer and fix as its section 5 says and run the next round; a round after the last allowed one ends as the task loop's last round does (Fix follow-ups for what is unresolved), unless the project keeps the `third-failed-round` hard stop. On PASS, go on to section 3 here: the tester does not run again, because the gate runs the full verify itself.

## 3. Commit everything

`git status --porcelain --untracked-files=no` must print nothing: the full verify runs on the working tree, and the gate fails on any uncommitted tracked change. Commit what is left, such as `progress.md` after `sw-factory work set-status`, or a `merge-gate.md` from an earlier run of the gate.

## 4. Ask before the full build

**Optional reuse for a final gate.** If the project has pinned every relevant external version with nonsecret labels in `efficiency.environment`, the lead can add `--reuse-full` in section 6 on the first run and any retry. In the in-repo layout, committing work records advances the product HEAD and requires a fresh run. Only a retry on the same HEAD can reuse the result. See the [configuration example](../../docs/guide/reference.md#reusing-a-passing-full-suite). Keep build approval, review, target and spot checks. Use this option separately from manual citation, `--no-verify` or `--milestone`. If versions are uncertain, require fresh verification.

An eligible fresh full pass saves `full-verification.md` and then `full-verification.json` under `<work>`, even if another gate check fails. Preserve both as evidence. Only an exact match on clean, unchanged inputs can cite that original run. Explain any fallback to fresh verification. On drift, start again on stable inputs. Never claim a reused result as a new run. A normal fresh run retires earlier credit.

**The full verify runs here, once per item** (F27), not at each task. For the default manual citation procedure, check whether it would show anything new: if an earlier full run passed (an Epic milestone demo's report, an earlier gate's `merge-gate.md` whose `verify-full` ran and passed, or a verify note, below) and only documents changed since its commit, do not run it again. Cite it instead: add `--verified-by <that report> --verified-at <the commit it tested>` to the gate (section 6). The gate checks that the report is committed, shows a passing run on that commit, and that only documents changed since; the record names the run, its commit and the files changed since. This needs no question to the owner. Cite an earlier `merge-gate.md` before the next gate run overwrites it: copy it from git (`git show <commit>:<work>/merge-gate.md`) when needed.

If `builds` in `sw-factory.yaml` is `ask`, ask the owner: "May I run the full verify command `<verify.full>` for the merge gate?" On an unconditional yes, add `--builds-approved` to the gate (section 6) and put the owner's answer in the next log note. On any other answer, ask the owner how to go on: pass `--no-verify` only when the owner tells you to in this chat (for example because they run the full build themselves), and the summary then says the full verify was skipped, and why. Don't pass `--no-verify` on your own: the full verify is the item's one run of the whole suite, so skipping it is the owner's call.

## 5. Spot-check one acceptance criterion

1. Pick one acceptance criterion this merge delivers: from `ticket.md` for a Fix, otherwise from the acceptance checks in `spec.md`. Prefer one a user would notice and that the tests cover least directly.
2. Check it yourself on the code at HEAD: run the product, the command or the screen it describes, and see the result. A test run alone is not a spot check.
3. Leave the tracked tree as it was: `git status --porcelain --untracked-files=no` still prints nothing afterwards.
4. Write the result as one line, `<criterion id or name>: <what you ran and what you saw>`, free of double quotes, `$`, backticks and `%`. If the criterion does not hold, do not run the gate: it is a defect, which goes back through the task loop as a new task in `plan.md` (an amendment).

## 6. Run the gate

`sw-factory gate <ID> --spot-check "<criterion: evidence>"`, adding `--builds-approved` when section 4 says so, or `--verified-by <report> --verified-at <commit>` when it cites an earlier passing run. Write `--spot-check="<criterion: evidence>"` if the text could start with a dash. It runs the full verify command, which can take long: run it in the background if your host limits how long a command may run.

The `size-cap` check reports additions, deletions and their sum for every track. When `merge.size_cap` is absent or null, size alone never blocks a merge or changes the track. A project can opt in with a positive integer. In the beside layout the limit applies separately to each target.

It prints the path of `<work>/merge-gate.md` and `GATE: PASS` or `GATE: FAIL`, and exits 0 (PASS), 1 (FAIL) or 2 (it could not run: the reason is on stderr; fix that and run it again). An exit 1 that says no passing panel summary was found means the review has not passed: go back to the task loop. Read `merge-gate.md`: one line per check (`base-merged`, `reviewed-commit`, `size-cap`, `id-unused-on-base`, `verify-full`, `spot-check`), `ok` or `FAIL`, with its detail.

## 7. Record the result

1. On PASS: `sw-factory work set-status <ID> --stage <the stage from section 1> --state "merge pending" --next "<next>" --note "Merge gate PASS (merge-gate.md)"`. `<next>` is `owner merges <branch> into <base>`, followed by what comes after the merge: after the item's last merge, `then apply the approved lessons and queue the follow-ups (orchestrate, Deploy and close, steps 6 and 7)`; after an Epic milestone, `then bring <branch> up to date with <base> and start M<n+1>`.
2. On FAIL: the same command with `--state "gate failed"`, the next step `fix <the failed checks>, then run the merge gate again` and the note `Merge gate FAIL: <the failed checks>`.
3. Commit `merge-gate.md` with `progress.md`, whatever the result, and push `<branch>` under the push rule (orchestrate section 8). Include any new full verification evidence and receipt retirement in that record commit.

## 8. PASS: hand the merge to the owner

This is the **merge** checkpoint. Give the owner, with evidence rather than a summary of it (the verification-before-completion skill):

- **What changed:** `git diff --stat <base ref>...HEAD -- . ":(exclude)sw-factory/work"`, and one line per task saying what it delivered.
- **Panel results:** for each task, its rounds and verdicts (`reviews/*-panel.md`), and every finding that was declined, with its reason (`reviews/disposition-*.md`).
- **Verify output:** the `verify-full` lines of `merge-gate.md`, pasted, the first line of each tester report, and the spot check.
- **Risks:** declined blocker or major findings, findings still unresolved after a task's last review round (the `open (unresolved after round <N>)` rows of `follow-ups.md`: the owner merges knowing them), test failures disregarded as not caused by the change, a full verify cited rather than run, choices settled by the decision ladder (their `decisions.md` rows, applied in commits with a `Factory-Decision` trailer), roles that ran on a fallback binding, and anything skipped (such as `--no-verify`).
- **Follow-ups:** the `open` entries of `<work>/follow-ups.md`.
- **The merge command**, for the owner to run (leave out the `pull` and `push` lines when there is no remote; if the project merges through pull requests, open one from `<branch>` to `<base>` instead):

  ```text
  git switch <base>
  git pull --ff-only
  git merge --no-ff <branch>
  git push origin <base>
  ```

Then wait. When the owner says it is merged, check it: `git fetch origin` (if there is a remote), then `git merge-base --is-ancestor <branch> <base ref>` exits 0. Hand back to orchestrate.

### When full verification fails

Before extended troubleshooting, apply the [risk assessment](../orchestrate/references/check-failures.md) to timing or environment discrepancies. A deferred measurement cannot justify a `VERIFY: PASS` note or a passing gate. Use section 9's exceptions only on their own evidence.

If `orchestration.failure_review` is configured, retain the gate's FAIL and the
unmodified verification output. The gate automatically captures every failed
command in a single attempt. For an actual Epic milestone verification with
failure assessment, add `--milestone N` to the gate command, matching the
latest reviewed task. Omit it for the final gate and for cited results.
Use the reported path, attempt, first failing exit code and complete ID list
with any group prefixes. Never repeat verification just to capture it. Ask the lead to assess the failed attempt before
deciding what to do. Identify the saved implementation assignment for the tested
change. A milestone uses `gate-m1` and a task from that milestone such as `M1-T1`
in place of `gate` and `T1`. Use the actual failure ID, exit code, session and log.

```console
sw-factory assessment request FEA-1 --task gate --kind full --attempt 1 --assignment-task T1 --result sw-factory/work/FEA-1-sample/reviews/gate-full-1.log --failed verify-full --exit-code 1 --implementer-session SESSION
sw-factory assessment run FEA-1 --task gate --kind full --attempt 1
sw-factory assessment record FEA-1 --task gate --kind full --attempt 1 --input FILE
```

Use exactly the returned `input` path as FILE. Show any pending assessment with the
gate report. The assessment cannot replace a verification result or authorize any
retry, approval, baseline edit or merge. Section 9 still applies.

## 9. FAIL: report and propose

Show the owner each failed check, with its detail from `merge-gate.md`, and what you propose. Don't merge, and don't weaken a check to make it pass: a gate bent to pass tells the owner the work is ready when it is not.

- **`base-merged`:** the base moved again; go back to section 2.
- **`reviewed-commit`:** commit the uncommitted changes it names (section 3); if product files changed after the review, run another review round (section 2, step 4). Files that belong to other work (other items' commits, the project's rule files such as `CLAUDE.md`, `AGENTS.md`, `REVIEW.md`, `TAILORING.md` and `sw-factory.yaml`) already pass this check when none of them is a file this item changes (F29); the record lists them.
- **`size-cap`:** the change exceeds the project's explicit `merge.size_cap` (the work folder and `merge.generated` files do not count; with `single` branching only this item's own commits are measured, F29). Propose a split: list the changed lines per file with `git diff --numstat <base ref>...HEAD -- . ":(exclude)sw-factory/work"`, then group the files by task or module into parts that each stay under the cap and build, pass the verify and make sense on their own; say which tasks go in each part and in what order the parts merge. For a Feature, that usually means stepping up to an Epic with one milestone per part (the intake skill, "Stepping up"). Splitting changes the plan and the scope, so the owner decides.
- **`id-unused-on-base`:** another work item on the base has this id. Its detail names the next free id; renaming the item is the owner's decision.
- **`verify-full`:** "ask the owner before the full build" means section 4 was skipped. A cited run the gate refused says why (code changed since, or the report does not show a pass on that commit): run the gate without the citation. A failure the change did not cause is handled as the task loop's section 6, step 7 says (F28): the environment broke before any test ran, so run the gate once more on the same commit; or only tests the change cannot reach, or tests on `sw-factory/baseline/flaky-tests.md`, failed, so write a **verify note** `<work>/reviews/gate-verify-<n>.md` whose first line is `VERIFY: PASS`, then the commit's full SHA, each disregarded failure and why the change cannot reach it (the output pasted), add a row per test to `follow-ups.md`, commit it, and run the gate with `--verified-by` that note and `--verified-at` that commit, telling the owner as information. For any other failure, keep the gate failed while you assess the cause. If a measurement is unreliable, follow the risk assessment above and require a passing full check on the approved scope before merging. For a confirmed defect, fix it through the task loop as a new task in `plan.md` (an amendment), then run the gate again.
- **`spot-check`:** the text was empty; do section 5.

## In the beside layout

The item's code is in its targets and its records are in `<records>`, as "In the beside layout" in `../orchestrate/SKILL.md` says. The gate checks each target against its own base, and the owner merges each target. Where this skill differs:

- **Names.** `<base>` is a target's base as `targets.yaml` records it, and `<base ref>` is `origin/<base>` in that target when the ref exists, otherwise the local `<base>`. Git commands on a target run as `git -C <path> …`, and every `fetch`, `switch`, `merge` and `pull` there as `git -C <path> -c submodule.recurse=false …`: with `submodule.recurse=true` in the owner's git config, a `fetch` in the root repo would also fetch every submodule, and the others would also move its submodules, other items' targets among them, to a detached HEAD.
- **Ready** (section 1): every target is on `<branch>`; `sw-factory target check <ID>` exits 0.
- **Up to date** (section 2): bring each target up to date on its own. First run `sw-factory target check <ID> <path> --fix` (task-loop, "In the beside layout"): git refuses to switch a target back while a merge is in progress, so this comes before the merge, not before its commit. Then fetch, check and merge: `git -C <path> -c submodule.recurse=false fetch origin`, then `git -C <path> merge-base --is-ancestor <base ref> HEAD`, and when that exits 1, `git -C <path> -c submodule.recurse=false merge --no-ff --no-commit <base ref>` (a plain `--no-commit` can fast-forward, which leaves nothing to commit). After the quick verify, commit the merge with `git -C <path> commit -m "<plain subject in the target's style>"` and no trailers, such as `Bring in the latest main`: never git's default message, which names `<branch>` and would reach the product's history with the owner's merge. Step 4's shortcut holds per target: in each target that took a merge, run its three `git -C <path> diff --name-only` commands without the `sw-factory/work` exclusion, against that target's reviewed commit. The gate's `reviewed-commit <path>` check applies the same rule (F21), so a merge that only took the base's files (in the root repo, the submodule pointer updates the product's automation commits) needs no new round. When a merge in any target changed what was reviewed, run the re-review round: there `<base sha>` is per target, `<start>` is `<path>@<base sha>, …` for every target, and the log entry reads `<last task> started at <path>@<base sha>, … (merge-gate re-review)`.
- **Commit everything** (section 3): no target has tracked changes (submodule pointers in the root aside), and neither has the records home, since the gate's `records-clean` check fails on any. Commit records by path. A `merge-gate.md` that a run wrote is committed, by path, before you run the gate again.
- **The full build** (section 4): `builds: ask` on any target (its own setting, else the project's) means asking the owner, once, for all of them. A cited run (`--verified-by`) is a report in the records home that names each target's commit; pass `--verified-at` the `<path>@<sha>, …` value it tested, naming every target. Cite it only when, in every target, that commit is an ancestor of HEAD and only documents changed since; otherwise run the full verify. A merge of the base after the run brought in code the run never tested, even when the review still covers the item's change (F21). The gate checks the same, per target.
- **Run the gate** (section 6) as `sw-factory gate <ID> --project <records> --spot-check "<criterion: evidence>"`, with the other options as above. Its checks: `base-merged <path>`, `reviewed-commit <path>` and `size-cap <path>` for each target, then `records-clean`, `id-unused-on-base` (no other folder in the records home has this id), `verify-full` (or `verify-full <paths>`, one per command, when targets use different full verify commands; each runs once, from the product root) and `spot-check`.
- **Record the result** (section 7) in the records home by path, and push no target. On PASS, `<next>` starts `owner merges <branch> into its base in each target, then finish the targets`, followed by what comes after the merge.
- **The merge** (section 8): show what changed per target (`git -C <path> diff --stat <base ref>...HEAD`) and give the owner these commands for each target. The owner merges and pushes, and the product's own automation updates the root's submodule pointers.

  ```text
  git -C <path> -c submodule.recurse=false switch <base>
  git -C <path> -c submodule.recurse=false pull --ff-only
  git -C <path> -c submodule.recurse=false merge --no-ff -m "<plain subject in the target's style>" <branch>
  git -C <path> -c submodule.recurse=false push origin <base>
  ```

  Fill in the subject for the owner, in the target's style (`git -C <path> log --oneline -10` shows it), such as `Merge the radio label fix`. Never leave it to git: its default, `Merge branch '<branch>'`, would put the factory's branch name in the product's history. When the target keeps a linear history (no merge commits in its log), give `git -C <path> -c submodule.recurse=false merge --ff-only <branch>` instead, which makes no merge commit. The same goes for every merge commit a skill makes in a target: a plain `-m` subject, never git's default.

  When the owner says it is merged, check each target: after `git -C <path> -c submodule.recurse=false fetch origin`, `git -C <path> merge-base --is-ancestor <branch> <base ref>` exits 0. Then run `sw-factory target finish <ID> <PATH>` for each target, which switches it back to its base; add `--delete-branch`, which deletes the merged local branch, only if the owner agrees. After an Epic milestone, keep the targets on `<branch>` for the next milestone and finish them after the last one.
- **A FAIL** (section 9) names the target in each per-target check. `reviewed-commit <path>` that says the target is not on `<branch>` (a detached HEAD or a branch of no work item): check its tracked files are clean, run the `sw-factory target check <ID> <path> --fix` it names, log the recovery as the task loop's "In the beside layout" says, and run the gate again. One that says the target is on another item's branch names that branch: the target stays there (`--fix` never moves it), so ask the owner which item goes first. `records-clean`: commit the records home's changes by path and run the gate again. `size-cap <path>`: count that target's lines with `git -C <path> diff --numstat <base ref>...HEAD`.
