# Multi-model orchestration

## Decisions and boundaries

Teams opt in with `orchestration` in the project settings. A missing section keeps
the original workflow. An empty mapping enables assignments and review checks.
Ownership, evidence collection, peer reviewers and failure assessment are separate
choices. No new package, installation or cross-machine lease is required.

The lead can use Codex or Claude. A task or document retains the profile of its
first lead, its original author and the reviewer assignments across a handoff.
Relative vendor rules follow that author. A new task uses the incoming lead's
profile. A policy change needs a new round and an explicit recorded owner decision.

## Records and concurrency

For each artifact, the factory freezes a round, its revision or tested target map,
and the policy before dispatch. Review categories retain one primary and can add
independent peers. The panel checks the current receipt, report digest, evidence
and open findings. An incomplete review cannot be accepted as a passing review.
A new invocation invalidates the earlier attempt.

Ownership uses one lead per item in the common Git directory on a single machine.
A worker has a grant for one exact assignment. Long commands register a job,
release the item lock while running and recheck authority before publication.
A transfer requires drained jobs and workers. Linked worktrees must share the
same records home. Approval records stay separate from prompts and test logs.

## What can be proven

Requested settings describe intent. A matching single-model Claude command result
can identify the model. Codex command events identify a thread. Relayed desktop
fields stay unverified. An optional Gemini review has no trusted model or effort
evidence here. No current source proves effort. Report mode flags unknown fields
and rejects mismatches. Required mode blocks dispatch when proof is unavailable.

## Independent failure assessment

After a failed quick, acceptance or full check, the lead records each failed ID,
the original log and exit code, the implementing assignment and all tested commits.
Each attempt has its own record. Capture the original command, its full failure
inventory, result digest, base revisions and uncommitted product state together.
The command tester and full gate retain failed checks automatically. The original
implementer and frozen reviewer bindings survive later profile edits. An initial quick failure can precede any panel.
The implementation snapshot stores the original author and policy without a vote.
Its assessment uses the reserved evidence folder `r0`. Review rounds still begin
at one and inherit that author and policy.

A fresh read-only command uses the other vendor
relative to the implementation. It receives the failed attempt and any matching
baseline evidence. It has no panel vote through this command. Its evidence uses
a separate reviewer ID tied to the failed attempt.

Publication rechecks the assignment, current authority, revision map, policy,
log digests, result path and invocation token. The lead can record only the exact
validated answer. Every failed ID must have one classification with a citation,
explanation and next action. Use `sw-factory assessment pending FEA-1` to find
missing or invalid answers. The assessment never alters the failed check, changes
a baseline or supplies an approval. The original retry and gate rules still apply.

The [CLI reference](../guide/reference.md#independent-failure-assessment) covers
both project layouts, command arguments, and how to use a saved baseline.
