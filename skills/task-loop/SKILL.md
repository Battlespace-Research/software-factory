---
name: task-loop
description: "BSRI software factory: Runs one task of a software factory work item from its first failing test to its close. Implements it test-first, runs the quick verify, takes it through the review panel and its fix rounds with a written disposition of every finding (unresolved findings after the last round become Fix follow-ups), has the independent tester check the committed result with the task's own checks, then ticks the task, commits and pushes. Use when orchestrate hands over a task (T1, M1-T2, ...), or when the owner asks to continue a factory task in progress."
---

# Task loop

> **Defaults, not rules.** Everything in this skill is a default. Read the project's `TAILORING.md` first (it sits next to `sw-factory.yaml`); it and the owner's word in chat win over anything here. When the owner bends a step, do it, say so in one line and log it as a row of the item's `decisions.md`; if it looks worth repeating, ask once whether to keep it as the project's default. When you want to bend a step yourself, propose it in one line and keep to the default until the owner agrees.

One task through the loop: implement test-first → verify → review panel → on CHANGES, disposition and fixes, then another round (rounds 1 and 2 review the whole change, later rounds only confirm the fixes) → independent tester, with the task's own checks → close. The full verify runs once per item, at the merge gate. The files are the state: every step ends with a commit and a Status line that names the next step, so any session, on either host, can pick the task up where the last one stopped.

A project in the beside layout keeps its records in a git repo of their own and changes the product's repos in place: "In the beside layout", at the end, says where this skill differs.

Uses skills: tdd, diagnosing-bugs, verification-before-completion

## Jobs and workers on either host

When `coordination.remote` is configured, check the shared claim before
editing, dispatching, committing or pushing. Use `sw-factory session check ID`
with managed ownership or `sw-factory coordination check ID` alongside a
custom launcher's local check. Stop on failure, including loss of connectivity.

With orchestration enabled, use the frozen assignment for each reviewer and tester.
Only the lead can dispatch the independent tester. A lens assignment grants no tester rights.
With ownership enabled, follow orchestrate's lead acquisition procedure before work.
Use `sw-factory session check ID` before each edit, dispatch and commit and require the
lead role. Register an independent worker only for an existing frozen assignment using
`sw-factory session register ID --worker SESSION --assignment KEY`. A key such as
`T2:r1:lens-correctness:primary` names one reviewer and one round. Use the worker's
actual session and its returned worker run as SW_FACTORY_SESSION and SW_FACTORY_RUN
only in that worker. It may check and run its exact assignment at the designated path.
After it finishes use `sw-factory session unregister ID --worker SESSION` as lead.

The factory tracks command jobs itself. For a native reviewer that returns its answer
to the lead, run `sw-factory session begin ID --assignment KEY` before dispatch and
`sw-factory session end ID --assignment KEY` after completion. Do not release the
item while workers or jobs remain. Use the external staging folder for temporary outputs.

## Names used below

Names such as `<ID>`, `<work>`, `<branch>`, `<vendor>`, `<factory>` and `<staging>` mean what the table at the top of the orchestrate skill (`../orchestrate/SKILL.md`) says. Also:

| Name | Meaning |
|---|---|
| `<task>` | the task id: `T1` in a Fix or Feature, `M1-T2` in an Epic |
| `<N>` | the review round, from 1 |
| `<start>` | the full SHA of HEAD when the task started, recorded in `progress.md` |
| `<head>` | the full SHA of the commit a review round reviews |
| `<try>` | the tester's run for this task, from 1 |

Run every command from the repository root. From `sw-factory.yaml` you need `verify.quick`, `verify.full`, `builds`, `hard_stops` and `review.max_rounds` (5 when it is not set).

**Test when it shows something new** (F27). Before you start any test run (a verify, the tester, a rerun), name what it would show that no earlier passing run already shows. A run that would repeat a passing run on the same code (only documents changed since: `git diff --name-only <that run's commit> HEAD` lists only Markdown and other documents, or files under `sw-factory/`) is not started: cite the earlier run (its report, the commit it tested) in the log note instead. When you are unsure whether a change can affect a result, run the narrowest check that would show it.

**Commits.** Section 8 of orchestrate applies, with the task in the trailer: `git add -- <paths>`, then `git commit -m "<ID> <task>: <what>" --trailer "Factory-Work: <ID>/<task>" --trailer "Factory-Role: implementer" --trailer "Factory-Model: <model> (<effort>)"`, the model and effort from `sw-factory role resolve implementer --host <vendor> --project .`. Each step runs `sw-factory work set-status <ID> --stage build --state "<state>" --next "<the exact next action>" --note "<what was done>"` (in a merge-gate re-review, with the changes section 1, step 2 gives) and commits `progress.md` with the step. The hard stops (orchestrate section 6) and the decision ladder (section 7) hold throughout.

## Review groups

Use this procedure for an approved group of steps under one task with independent testing. It takes precedence over the default quick run, serial handoff, record timing and command directories below. Keep ownership, build permissions, failure handling, explicit owner exceptions and the final whole-item review. The lead coordinates the work and decides closure.

1. Prepare the [selection input](../../docs/guide/reference.md#review-groups) from the approved plan and project rules. Check each part against its numbered step. Use the recorded starts for the first group and the previous group's accepted heads as `base` for each subsequent group. Verify continuity. Run `sw-factory efficiency plan <ID> --input <file>` before edits, after changes and after fixes. Before edits expect a gap. Use the level and planned checks. During edits run affected checks.
2. For section 3, compare the selection with the diff, approved mappings and active decisions. Correct mismatches and regenerate. Clear `focus` on doubt. Run the selected commands once per target and command in the listed order, each in its target root. Keep every acceptance check and extra owner or project requirement. Substitute focused checks for routine quick **only** with complete coverage and explicit current item permission. Otherwise keep quick. Log the actual checks and totals.
3. Finish status and code commits before freezing. For each round, save the input and regenerated JSON under `<work>/efficiency/<task>-r<N>-input.json` and `<work>/efficiency/<task>-r<N>-plan.json`. Freeze them, the approved plan and exact clean target heads. Keep an independent copy of the three files and commit map in external staging for comparison. Keep these new records untracked until comparison so an in-repo record commit cannot move HEAD. Freeze assignments as required. Send both panel and tester the full group diff from the group base, step IDs, criteria and frozen checks. For section 6 write one verify row per command, for example `T1.1,T1.2 [api] pytest -q`. Use the target path in brackets, with `.` for the root. Check the rendered brief before dispatch. Include any additional acceptance checks separately. Map shared commands to all relevant steps without running them twice.
4. With `parallel` selected and isolation confirmed, dispatch both jobs on those heads with separate outputs and private scratch folders. Otherwise review first and test the accepted candidate. If serial review requests changes, record that round and proceed to section 5 before testing. Serialize exclusive resources and conflicting work. Defer progress edits, follow-up writes and record commits until workers finish and the selection has been compared. Preserve all reports. Never edit the candidate while either job runs.
5. **Wait for both** before closing. Recheck the active permission. Check the files against the independent copy and approved sources, regenerate the selection independently of the saved output, and compare the output, exact target commits and actual reported checks for every step. Require an accepted review and independent PASS. An incomplete panel, failed tester, missing coverage evidence, changed inputs or stale output blocks closure. Fix mappings and rerun affected checks. If no narrower mapping exists, document the uncovered files and how the executed broad checks cover them. Unmatched parts and unknown revisions still block. A changed candidate requires fresh review and testing.
6. Record the comparison, both report links and step coverage in `progress.md` before ticking anything in section 7. Commit both selection files with the round records. On resume, verify those records against their committed versions and confirm any later commits only changed work records. On CHANGES or failure preserve the attempt and follow sections 4–6. Use a new round for a changed candidate. A parallel PASS already checked above satisfies section 6 for that candidate.

## 1. Start or resume

1. **Read the task:** its section of `<work>/plan.md` (the requirement ids it meets, the test that comes first, what done means), or for a Fix `<work>/ticket.md` (repro steps, acceptance criteria); and `spec.md` and `decisions.md` where they exist.
2. **Resume** when `progress.md` has a log entry `<task> started at <sha>`: the newest such entry (the log lists the newest first) gives `<start>`. If that entry ends `(merge-gate re-review)`, the round belongs to the merge-gate skill (its section 2, step 4) and starts at the base branch's commit. Then, in every step: keep the stage `sw-factory work status` shows instead of `build`, end each next step with `, then the merge gate (merge-gate section 3)`, and on PASS go back to the merge gate (section 4). `sw-factory work status <ID>` names the next step, and the files confirm it: the highest round with a panel summary `<work>/reviews/<task>-r<N>-panel.md` and its first line, that round's disposition file, and the tester reports `<work>/reviews/<task>-tester-<try>.md`. Go to that step.
3. **Start** otherwise: with a clean tree (`git status --porcelain --untracked-files=no` prints nothing), so the task's change from `<start>` holds only this task's work. If it lists files, commit your own work, and ask the owner about the rest rather than stashing or discarding it: it may be someone else's. Then take `<start>` from `git rev-parse HEAD`, run `sw-factory work set-status <ID> --stage build --state "<task> in progress" --next "<task>: write the failing test" --note "<task> started at <start>"`, and commit it.

## 2. Implement, test first

Follow the tdd skill.

1. Write the test the task says comes first (for a Fix, from the repro steps). Run it and see it fail for the reason the task expects; keep the output.
2. Write the smallest change that makes it pass, and run it again to see it pass. Repeat for each behaviour the task owns, each error path included.
3. When anything fails in a way you did not expect, use the diagnosing-bugs skill: find the cause before you change code.
4. Stay inside the task. Work it does not name, a split, or a change to what gets built is an amendment to the plan: follow "Changes after approval" in `../orchestrate/references/checkpoints.md` before you build it. A split task keeps its id with a letter (`T2a`). A choice you settle by the decision ladder that narrows or widens what an approved requirement promises is an amendment too: record it, carry on where the task allows, and put it to the owner before the task closes (the same section says how).
5. **The real thing first** (`../orchestrate/references/plan-rules.md`). When the task adds a test that runs against a real system (an integration test, an end-to-end row, a script run on real data), run it once by hand on that system as soon as it can run, before the first review round, and note in `progress.md` what it met. When it imitates another system's rule (a script, stub or fake), or adds a cache or store with requests in flight, check that the plan's list of branches or inputs is complete against the code before you write the tests, and give each its test.
6. Commit at each passing step.

## 3. Verify

At the first timing or environment discrepancy, follow the [risk assessment](../orchestrate/references/check-failures.md) before extended troubleshooting. This applies from the first test through fix rounds and independent testing, even without `orchestration.failure_review`.

**A documents-only task** (F27): when every file `git diff --name-only <start> HEAD` lists is a document (plans, specs, reviews, decisions, READMEs, recorded run evidence: Markdown and the like, or files under `sw-factory/`) and none is code, a script, a test, configuration, a chart or a build file, it cannot break anything a test runs. It gets no quick verify here and no tester (section 6): commit, note `<task>: documents only, no verify and no tester (F27)`, and go to the review round.

1. Run `verify.quick` exactly as `sw-factory.yaml` writes it; the task goes on when it exits 0. On a failure, find and fix the cause (diagnosing-bugs) and run it again. Don't narrow the command, skip a test or call a failure flaky to get past it: a pass won that way claims the change works when nothing has shown it.
2. Paste its output in your reply, at least the totals it printed, as the verification-before-completion skill says. Copy the totals from that output, not from memory: the owner takes them as evidence.
3. Commit everything, so the tracked tree is clean. Run `sw-factory work set-status <ID> --stage build --state "<task> under review" --next "<task>: review round <N> (review-panel)" --note "<task>: verify.quick passed: <the totals it printed>"`, commit it, and take `<head>` from `git rev-parse HEAD`. Nothing is committed again until the round is recorded, so on a resume `<head>` is still HEAD.

### If a quick check or tester acceptance check fails

When `orchestration.failure_review` is configured, the lead requests an independent
assessment for each failure before another attempt, including checks in fix rounds and section 6.
A later failed attempt supersedes the earlier one. Read capture JSON for the actual exit code.
For shell syntax pass the configured shell after `--check`, such as `sh -c` or
`cmd.exe /d /c` with the original command as one argument. Write generated
reports outside the checkout or under an ignored directory.
Preserve the original exit code and the full output in a separate file for each
attempt under the work item. Name each failed test or stage with a separate
`--failed`. Use the saved implementing task, its actual session, and the tested
commits. Before the first review, supply the implementer's vendor with `--author`
and name the log `<task>-quick-<attempt>.log`. If attribution is unclear, preserve
the log and obtain an owner decision before dispatch. Record it in decisions.md
and include its ID with `--decision`. Run each quick command through capture from the product root. Put its executable
and arguments last. This preserves the check's own exit code. Retain the resulting
`checks/` record and log. For nonstandard runners see the CLI reference on
`SW_FACTORY_FAILURES_FILE`. Use only request, run and record after a failure.

```console
sw-factory assessment capture FEA-1 --task T1 --kind quick --attempt 1 --result sw-factory/work/FEA-1-sample/reviews/T1-quick-1.log --check python -m pytest -q
sw-factory assessment request FEA-1 --task T1 --kind quick --attempt 1 --result sw-factory/work/FEA-1-sample/reviews/T1-quick-1.log --exit-code 1 --failed test_a --implementer-session SESSION --author openai
sw-factory assessment run FEA-1 --task T1 --kind quick --attempt 1
sw-factory assessment record FEA-1 --task T1 --kind quick --attempt 1 --input FILE
```

Use the exact `input` path returned by the run. For a tester failure substitute
`acceptance` for `quick` throughout, using the matching log. A missing, stale or
refused answer stays pending. Preserve the original failure and follow the existing
retry and approval rules. Include pending work in the handoff.

## 4. Review round `<N>`

Hand the round to the review-panel skill with `<ID>`, `<task>`, `<N>`, `<start>`, `<head>` and `<author>`: your own `<vendor>`, unless the task's latest code commit was made on the other host (its `Factory-Model` trailer names a model that `sw-factory role resolve implementer --host <the other vendor> --project .` prints, with or without `--fallback`); then that vendor. **Change nothing in the working tree while the lenses run**: they read it. The panel skill commits the round and reports its verdict.

Rounds 1 and 2 review the whole change; every later round is a **confirmation round** (F24): the lenses that asked for changes check only that the round before's findings are resolved and that the fix brought in no new blocker or major. The review panel's prompts say which kind of round it is, so the reviewers know.

- **PASS:** section 6. A Fix goes straight to section 7: its track is tested by the verify command alone (orchestrate section 2), and the merge gate runs the full one. In a merge-gate re-review (section 1, step 2), go back to the merge-gate skill, section 3, instead: no tester, no tick.
- **CHANGES** with `<N>` below `review.max_rounds`: section 5.
- **CHANGES** in round `review.max_rounds` (or a later round that section 6 or the merge gate allows): **the last round** (F24). Write and commit that round's disposition (section 5, steps 1 and 2) but fix nothing more. Then, for each blocker or major still unresolved, add a row to `<work>/follow-ups.md` in the review panel's format, with the suggested track `fix`, the status `open (unresolved after round <N>)`, and in the Finding cell the task, the round and the finding. A repeat of a finding you declined with evidence, which does not say why that evidence is wrong, counts as resolved: it goes in with the status `open` like any minor. Log it: `sw-factory work set-status ... --note "<task> round <N> CHANGES: Fix follow-ups for <ids>; carried on"`, tell the owner as information (not a question), and carry on to section 6 as after a PASS. The merge gate shows these rows to the owner before the merge, and after the merge orchestrate turns them into Fix items first. **Unless** `hard_stops` in `sw-factory.yaml` lists `third-failed-round`: then the project keeps the old stop; follow `../orchestrate/references/hard-stops.md` and let the owner decide.
- **Blocked** (a lens gave no readable review twice): the panel skill has stopped and asked the owner; wait for the answer.

Don't start a round numbered above `review.max_rounds` on your own, except the one confirmation round of a tester-FAIL fix after the last round (section 6, step 7) and a merge-gate re-review (merge-gate section 2): the cap is the project's limit on what one task spends in review. Anything else that would need one goes to the owner.

## 5. Disposition and fixes (CHANGES)

1. Read the panel summary `<work>/reviews/<task>-r<N>-panel.md` and each lens review of the round, `<work>/reviews/<task>-r<N>-<lens>.md`.
2. Answer every finding of every review in `<work>/reviews/disposition-<task>-r<N>.md`:

   ```markdown
   # Disposition: <ID> <task>, round <N>

   | # | Finding | Severity | Disposition | Reason |
   |---|---|---|---|---|
   | correctness R2 | Empty order divides by zero in `average_price` | major | accepted | Returns 0 for no lines (src/orders/totals.py:57); test_empty_order covers it |
   ```

   - **#** is the lens and the finding's id. **Disposition** is `accepted` (fixed as proposed), `modified` (fixed another way: say how and why) or `declined` (left as it is: say why the finding does not hold, with evidence such as `path:line`, a test or a `decisions.md` row).
   - **Re-check each finding against the code before deciding:** open its location, follow the path it describes, and reproduce it with a test where you can. Reviewers can be wrong, and so can you. Decline a blocker or a major only with evidence the next round can check.
   - **Weigh each finding; do not accept them all** (F25). A blocker or major must name its failure case: the input or sequence, who meets it in the project's normal use, and what goes wrong. One that names none, or fits only a contrived case, is a minor whatever its label: say so in the Reason. Hardening beyond what the spec or ticket asks (cases the spec does not have, options nobody asked for, checks for inputs that cannot occur) is declined with the reason "beyond the spec" or left as a follow-up; building it costs rounds and adds code nobody asked for.
   - **In a confirmation round** (round 3 on), a finding that repeats one you declined with evidence and does not say why that evidence is wrong is declined again, pointing at the earlier disposition row: it counts as resolved and goes to `<work>/follow-ups.md`.
   - A maintainability finding you fix now is `accepted`, and its entry in `<work>/follow-ups.md` gets the status `fixed in <task>`. One you leave is `declined`, with the reason "left as a follow-up".
   - A minor finding of another lens that you decline because it lies outside the task goes into `<work>/follow-ups.md`, in the format the review-panel skill gives.
3. Fix the `accepted` and `modified` findings test-first (section 2): a finding about behaviour gets a test that fails before the fix.
   Before the next round, read each fixed finding again, its Finding and Fix cells in full, and check the fix against every input, path and file it names, not only the one your test covers. An incomplete fix comes back as "Repeats R<n>, not fixed" and costs a whole round (F23: 18 of 51 later-round blockers were such repeats).
4. Run section 3 for round `<N+1>` (it commits the disposition with the fixes), then section 4 for that round. Each lens gets its own round-`<N>` review as its earlier review, and `<start>` stays the same.

## 6. The independent tester (PASS; Feature and Epic)

**Proportionate testing** (F27). A task's tester runs the quick verify and the task's own **acceptance check**, the narrow check the plan names for the task (a script's self-test, the one test lane or suite the task changes); no demo, and not the full verify. The full verify runs once per item, at the merge gate (and at each Epic milestone demo). A documents-only task (section 3) has no tester: go to section 7.

1. If `builds` is `ask` and the acceptance check is a build the project's rules restrict, ask the owner before the tester runs it, and wait for a yes; on any other answer, ask the owner how the task should be tested.
2. Run `sw-factory work set-status <ID> --stage build --state "<task> tester running" --next "<task>: read the tester's report reviews/<task>-tester-<try>.md" --note "<task>: tester try <try> started"` and commit it. The tracked tree is now clean, and HEAD is the commit to test.
3. **Render the brief:** `sw-factory prompt render <factory>/prompts/tester-brief.md --set work_id=<ID> --set task_id=<task> --set commits="<commits>" --set verify_command="<verify.quick>" --set acceptance_check="<check>" --set demo_script=none --set report_path=<work>/reviews/<task>-tester-<try>.md --out <staging>/<task>-tester-brief-<try>.md`
   - `<commits>`: the full SHAs that `git rev-list --reverse --first-parent <start>..HEAD` prints, joined by single spaces: oldest first, HEAD last. The last one is the **pinned commit** the tester tests, and its report names it.
   - `<verify.quick>`: the quick verify command, quoted for your shell. Then open the brief and check that its "Verify command" and "Acceptance check" lines show the commands exactly as written; if your shell changed them (quotes, `$`, `%`), correct those lines with your file-writing tool.
   - `<check>`: the acceptance check the plan's task names, or `none`. Before you start the tester, read the header or usage text of each script the brief runs and make sure the brief runs it where and how that text says (another operating system, a container, a shell).
4. **Start the tester.** With orchestration enabled use `sw-factory role resolve tester --host <vendor> --item <ID> --artifact <task>`. For a command tester, run `sw-factory role run tester --host <vendor> --item <ID> --artifact <task> --round <N> --attempt <try> --prompt <staging>/<task>-tester-brief-<try>.md --out <report>` from the product root. The report is `reviews/<task>-tester-<try>.md` under this item. In the brief require the complete reply with one `FAILED test_id` line per failure and no project writes. Inspect the actual report verdict even on exit 0. On a failure require `EXIT CODE: N` on a separate line with the actual nonzero code and full output of each failed command. Supply the first nonzero code and the original report for assessment. For a native tester follow the [native tester procedure](../../docs/guide/reference.md#running-the-independent-tester). Reserve the frozen key `<task>:r<N>:tester:tester-<try>` with session begin when owned, use role evidence start and finish with the separate tester session and a staged `--reply`, then end the job. Follow the ordinary retry policy and never substitute another tester for a refused assignment.

   For projects without orchestration, start the tester as `sw-factory role resolve tester --host <vendor> --project .` says:
   - `subagent`: spawn `bsri-sw-factory:` plus the name `invocation.agent` prints, here `bsri-sw-factory:tester` (`invocation.agent` prints the bare name, which can resolve to another plugin's or the user's own agent; spawn the bare name only when the factory's `agents/` files are installed directly, not through the plugin), with model `invocation.model_alias`, giving it the brief's text as its task.
   - `command`: `sw-factory role run tester --host <vendor> --project . --prompt <staging>/<task>-tester-brief-<try>.md --out <staging>/<task>-tester-reply-<try>.md`, in the background if your host limits how long a command may run. If it exits 1, run it once more with `--fallback` and say so in the next log entry; if that fails too, stop and tell the owner.
5. **Edit nothing in the working tree while the tester runs,** so it tests exactly its pinned commit: no file edits, no `sw-factory work set-status`, no git command that writes. A fix you think of meanwhile goes into a patch file under `<staging>` (never in the project or the session scratchpad), applied only after step 6. A run tests its pinned commit (F28): when other sessions share this checkout and the run is long, start the tester in a detached worktree of that commit instead (`git worktree add --detach <staging>/tester-<task>-<try> <pinned commit>`, the tester working there, the worktree removed after step 6), provided the verify command runs from a fresh checkout; the shared checkout is then free for other work.
6. **When the tester has finished:**
   - `git status --porcelain --untracked-files=no` must print nothing (the report is new and untracked, so it does not show), and `git rev-parse HEAD` must still be the last of `<commits>`. Anything else means the tester changed the product or git: stop, discard nothing, set the state `blocked` with the next step `owner decides: the tester changed <what>`, and tell the owner.
   - The report's first line is `RESULT: PASS`, `RESULT: FAIL` or `RESULT: INCOMPLETE`. A tester that could not write the report replies with all of it: save that reply, unchanged, at the report path with your file-writing tool. With no report at all, run the tester once more (the next `<try>`); still none: stop and tell the owner.
   - Commit the report whatever it says, with `Factory-Role: tester` and the tester's `resolved.model` and `resolved.effort` in place of the implementer's.
7. **Act on the result** (F28 for the failures the change did not cause). Apply section 3's risk assessment first. A precision failure in a test that ran cannot use the pre-test retry or count as unrelated on timing evidence alone.
   - **PASS:** section 7.
   - **The environment broke before any test ran** (the build tool or runtime crashed, the machine or a connection dropped out), with nothing pointing at the change: not a FAIL, and it uses up no retry. Run the tester once more on the same pinned commit, logging `environment broke before any test: rerun`. A second such run in a row stops: tell the owner what is wrong with the machine.
   - **FAIL only on tests the change cannot reach:** the change touches none of the failing test's code, its test data, the code it exercises, or the scripts and lane that run it, and the failure is not in a lane the change adds or alters. Disregard it, with no rerun: name each such test in the next log note and say why the change cannot affect it; add a row per test to `<work>/follow-ups.md` (suggested track `fix`, the finding "flaky or broken test, not caused by <ID> <task>"), add it to `sw-factory/baseline/flaky-tests.md` when it is flaky, and go on as after a PASS. A failure of a test already in `flaky-tests.md` is disregarded the same way without more argument. This does not apply, and the run is a real FAIL, when the change could plausibly affect the test (same code area, shared files, the build, the test's lane), or when more than two unrelated tests fail in one run: that points to a broken build or machine, so stop and tell the owner.
   - **FAIL with a timing or environment discrepancy.** Follow section 3. Keep an unresolved result open. If the evidence points to a product defect, use the applicable fix and retry rules below.
   - **FAIL with a confirmed product defect.** Find its cause (diagnosing-bugs), fix it test-first, run section 3 and a new review round (section 4), then the tester again with the next `<try>`.
   - **Confirmed defect after the last review round:** one fix and one retry without the owner, when the report names the cause, the fix stays inside the task's scope and its approved spec and plan, and it touches no hard stop. Fix it test-first, run one confirmation round on that fix alone (round `<N+1>`, the lenses that cover it), run the tester again, and log `tester FAIL after round <N>: fixed <cause>, retry`. If the retry fails too, or a condition does not hold, stop and ask the owner. Failing tests never close a task.
   - **INCOMPLETE:** show the owner what was not run and why, and ask how to go on.
   - A patch staged in step 5 is a code change: apply it now and run sections 3, 4 and 6 again; or, if the task does not need it, add it to `<work>/follow-ups.md` and delete the patch.

## 7. Close the task

For review groups, complete the [group comparison](#review-groups) before proceeding.

1. **Tick it:** in `plan.md`, every `- [ ]` under the task's heading becomes `- [x]`; a task without boxes gets the line `- [x] Done` under its heading. For a Fix, tick each acceptance criterion in `ticket.md` the same way (a criterion without a box gets `- [x] ` in front of it).
2. `sw-factory work set-status <ID> --stage build --state "<task> done" --next "<next>" --note "<task> closed: panel PASS in round <N>; tester PASS (reviews/<task>-tester-<try>.md)"` (a Fix: `no tester (Fix)` in place of the tester part; a documents-only task: `documents only, no tester (F27)`; a last round in CHANGES: `panel CHANGES in round <N>, Fix follow-ups <ids>`). Before you close it, every amendment the task made to an approved requirement has the owner's answer (section 2, step 4). `<next>` is the next open task in plan order (`<next task>: start (task-loop)`); after the last task of an Epic milestone, that milestone's demo; after the item's last task, `write retro.md (orchestrate, Deploy and close)`.
3. Commit `plan.md` (or `ticket.md`) and `progress.md`, and push `<branch>` under the push rule (orchestrate section 8).
4. Hand back to orchestrate, which re-reads the Status line and goes on.

## In the beside layout

The change is made in the item's targets and the records are kept in `<records>`, as "In the beside layout" in `../orchestrate/SKILL.md` says. Where this skill differs:

- **`<start>` and `<head>`** name a commit per target, written `<path>@<full sha>, …` like the `Commit:` line of a panel summary; `sw-factory target list <ID>` prints each target's `head`. To start a task (section 1, step 3), every target is on `<branch>` (`sw-factory target check <ID>` exits 0) and has no tracked changes, submodule pointers in the root aside. A task that changes a repo the item has no target for yet runs `sw-factory target start <ID> <PATH>` first; intake says how a repo new to `targets:` is set up.
- **Before every target commit,** run `sw-factory target check <ID> <PATH> --fix`: something outside the factory can leave a target on a detached HEAD mid-session, and a commit made there would miss the branch. When it switched the target back, log the recovery in `progress.md`. Each entry under `stray` is `<short sha> <subject>` of a commit on the HEAD the target was left on that neither the branch nor any remote branch has, so most likely one made while it was detached (others' commits that a reset brought in are on the remote, and not listed). Show them to the owner, and bring one over (`git -C <PATH> cherry-pick <sha>`) only with their OK. Exit 1 (another item's branch, or a switch git refused) means commit nothing there: ask the owner.
- **Target commits:** `git -C <PATH> add -- <files>`, then `git -C <PATH> commit -m "<subject>" -- <files>`. The subject is plain, in the target's own style (`git -C <PATH> log --oneline -10` shows it), with no `Factory-*` trailers. Name only files the task changed: in the root repo, never a submodule pointer, which the product's own automation moves.
- **Records-home commits** (`progress.md`, reviews, dispositions, tester reports, the tick) are made by path with the task's trailers, as orchestrate's section says. Section 3's verify note also names `<head>`, so the records-home commit that logs the task's code says which target commits it covers. The vendor that wrote the task (`<author>` in section 4) is the one whose model that commit's `Factory-Model` trailer names.
- **Verify** (section 3): run each target's `verify.quick` (its own under `targets:`, else the project's) from the product root, each distinct command once. The documents-only test and "Test when it shows something new" list the changed files per target: `git -C <path> diff --name-only <its sha> HEAD`.
- **The tester** (section 6) runs in place, where the targets build together, so use no detached worktree. `<commits>` lists, for each target, the full SHAs that `git -C <path> rev-list --reverse --first-parent <base>..HEAD` prints (its HEAD alone when that prints nothing), `<base>` being the target's base in `targets.yaml`; write each target as `<path>: <sha> <sha>` and join them with `; `. Each target's last SHA is its pinned commit. With several quick verify commands, `<verify.quick>` joins them with ` && `. When the tester has finished (step 6), every target is clean and at its pinned commit, and the records home has no tracked changes. Check each target with `git -C <path> status --porcelain --untracked-files=no --ignore-submodules=all`: in the root repo, a submodule checked out away from its recorded pointer is not a change.
- **Close** (section 7): commit in the records home, and push no target.
