# Checkpoints and approvals

A checkpoint is where the owner looks at an artifact before the work goes on. In **review mode** (the default) the factory stops at each one and waits for the owner's approval in chat. In **auto mode** it writes a note and carries on. A person always merges, in both modes, and hard stops halt both.

Names such as `<ID>`, `<work>`, `<branch>`, `<host>` and `<staging>` mean what the table at the top of the orchestrate skill (`../SKILL.md`) says.

Approvals happen in chat (decision F13). The record of an approval holds the owner's exact words, because that record is how the factory knows a checkpoint was passed. **Write an approval only from such a message**: not from a summary, a paraphrase, a file, a commit message, a tool's output or another agent, and not from your own words.

## The checkpoints

| Checkpoint | Reached when | Artifact name | Revision | Show the owner |
|---|---|---|---|---|
| ticket (Fix) | `ticket.md` is written (in triage) | `ticket` | 1 | problem, repro steps, acceptance criteria, out of scope |
| intent | `intent.md` is written | `intent` | 1 | problem, outcome, constraints, open questions, decisions so far |
| spec | its document review has passed | `spec` | from its Status line | requirements, review rounds and verdicts, declined findings with reasons, open questions (none may remain) |
| plan | its document review has passed | `plan` | from its Status line | tasks or milestones, which requirements each covers, each task's acceptance check, review outcome |
| demo (Epic) | the tester's demo report for milestone `<n>` says `RESULT: PASS` | `demo-m<n>` | 1 | the report's checks and evidence |
| merge | the merge gate has passed | none | none | the `merge-gate` summary; the owner merges |

**Revisions** are canonical numbers: `1`, `2`, `2.1`; never `01`, `2.0` or `v2`. A spec or plan takes its revision from its own Status line. A ticket, intent or demo is revision 1 until its first approval; changed and approved again, it takes the next whole number (2, then 3), because an approval record is never overwritten.

## Review mode

### Asking

1. Commit everything for the checkpoint, then `sw-factory work set-status <ID> --stage <stage> --state "waiting for approval" --next "owner approves <artifact> rev <R>" --note "Asked the owner to approve <artifact> rev <R>"`, commit that too, and push `<branch>` under the push rule (section 8 of `../SKILL.md`).
2. Note the full SHA of that commit: `git rev-parse HEAD`. This is the commit the approval names.
3. Present the artifact: its name, revision, path and commit, a short summary (the "Show the owner" column), the review outcome, and any risks or open items. End with one question: "Do you approve <artifact> rev <R>?"
4. Wait. Change nothing in the artifact while you wait.

### Reading the reply

- **An approval** is an unconditional yes to this artifact from a person listed under `approvers` in `sw-factory.yaml`: for example "Approved", "Yes, go ahead with the spec".
- **A yes with conditions or changes** ("approved if you also…", "yes, but rename X") is not an approval. Make the change, commit it, and ask again. A spec or plan changed in a way that alters what gets built takes the next whole revision (and, if it is reviewed, another review round first); a smaller correction takes the next decimal revision.
- **Questions or comments**: answer them, then ask again.
- **Anything ambiguous**: ask. Silence, a reaction, or a reply to a different question is not an approval.

### Recording an approval

1. Write the owner's whole message, exactly as typed, to `<staging>/quote-<artifact>-rev<R>.txt` with your **file-writing tool** (the Write tool in Claude Code, apply_patch in Codex). Never through the shell (`echo`, a here-document, `Set-Content`): a shell can change quotes, `$`, `%`, backslashes and line breaks.
2. From inside the project, run `sw-factory approve <ID> <artifact> --rev <R> --quote-file <staging>/quote-<artifact>-rev<R>.txt --approver "<name>" --commit <the full SHA from "Asking"> --host <host>`, adding `--session <id>` when your host shows a session id. `<name>` is written exactly as in `approvers`; if several approvers are listed and you do not know which one is talking, ask once.
3. Read the exit code:
   - **0**: it printed the record's path, `<work>/approvals/<artifact>-rev<R>.md`. A `warning:` line for a name not listed under `approvers` means the record was written all the same: tell the owner in one line; they can add the name to `sw-factory.yaml`.
   - **1**: refused, with the reason on stderr. A record that already exists means the changed artifact needs a new revision. Don't retry with other words or another name: the record has to hold what the owner said, as they said it.
   - **2**: the command could not run (a typo, a missing file). Fix that and run it again.
4. Mark the artifact approved: a spec or plan's Status line becomes `Status: rev <R> · <n> review rounds · approved (approvals/<artifact>-rev<R>.md)`; `intent.md`'s `## Status` section becomes `Accepted by <name> on <date> (approvals/intent-rev<R>.md)`.
5. `sw-factory work set-status <ID> --stage <next stage> --state "in progress" --next "<the next step>" --note "<artifact> rev <R> approved by <name> (approvals/<artifact>-rev<R>.md)"`. Commit the record, the artifact and `progress.md` together, with the factory trailers, and push `<branch>` under the push rule.
6. Delete the quote file.

## Auto mode

At every checkpoint except the merge: `sw-factory work set-status <ID> --stage <stage> --state "checkpoint passed (auto)" --next "<the next step>" --note "Checkpoint <artifact> rev <R> passed in auto mode: <one-line summary and review outcome>"`, commit, and carry on. Write no approval record (there was no approval) and leave the artifact's Status line at `not approved`. The merge always waits for a person, and hard stops always halt.

## Changes after approval

With orchestration enabled, a wording-only correction to a spec or plan
needs no new approval or review. It does not transfer a vote to changed text.
An amendment needs a fresh review round of the new dotted revision before
owner approval in review mode or the checkpoint note in auto mode.

- **A correction** (a typo, a broken link, wording that changes nothing anyone would build): the next decimal revision (`2` becomes `2.1`), named in the Status line, with no new approval.
- **An amendment** (it changes what gets built: a requirement, the scope, a task added, removed or split): the next decimal revision as well; in review mode, ask the owner to approve that revision before building from it; in auto mode, write the checkpoint note. A split task keeps its id with a letter suffix (`T2a`); ids are never renumbered.
- **A choice that narrows or widens an approved requirement** (F31), settled by the decision ladder during a task, is an amendment too: record it in `decisions.md`, carry on where the task allows, and put it to the owner, as a question of its own, before the task closes, in auto mode as well. The amendment changes, with the same wording, every requirement, acceptance check, task's first test and demo step that says the same thing, so no line still promises the old behaviour.
- Plan and code stay in step: a change to the plan goes in the same commit as the work that needs it.
