# Matching reviews to the work they authorize

## R1. Document identity

Projects with orchestration match the revision and a SHA-256 digest of the body.
Use `Status: rev 2.10` on the first line or immediately after a level-one title,
with at most one empty line after the title. Both parts are positive integers
without leading zeros. Dotted amendments retain their spelling, so 2.1 and
2.10 are distinct. Whole revisions keep their historical integer representation.

Read UTF-8 without a leading byte order mark and normalize line endings to LF.
Remove only the recognized status line and its line ending. This lets a review
count change while keeping the title, separators and body under review. A
changed revision or body requires a new round. Historical approvals remain
readable. Projects without orchestration retain their existing revision rules.

## R2 and R3. Owner decisions and saved objections

Only a complete CHANGES at the configured round limit can receive an exception.
The owner records a reason, a disposition and the exact decision printed by
combine. The decision must be unique, current and attributed to a configured
approver. An exception does not replace document approval or change a test result.

Approval and the merge gate recheck the latest review before publication.
They compare the assignment, recomputed votes, summary, applicable policy,
targets, decision and disposition. The record keeps the verdict, reviewed
artifact and revision or commit map, round, decision ID, digest and location of
a preserved copy of the summary. The copy survives recombination. The gate
records the reviewed identity separately from the commit it verified. A failed
check remains a failure. Ordinary records need no additional fields.

## R4. Interrupted review commands

With ownership off and verification in report mode, the original lead can retry
a stopped command normally or confirm it stopped and switch to a separate
eligible host reviewer. This is limited to the same reviewer assignment.
A host start cannot stop a process, replace a tester or revive a completed vote.

Command reservation, publication and host operations share one reviewer lock.
The provider runs outside it. A durable marker records the handoff before the
old evidence closes. Recovery reconciles the original receipt, failed command,
new attempt and host reservation. It copies the prior receipt before replacing
it atomically, retaining unresolved objections. An unfinished handoff resumes
with the same inputs. Once the new receipt is published, use the matching
host finish. A late command cannot publish and an old token cannot be reused.

## R5. Failure reporting

An interrupt or process exit retains its original meaning. A timeout stays
visible even if process cleanup fails. The factory reports cleanup errors
separately and withholds credit if a successful command cannot finish cleanup.
A cleanup error means the operator should check whether the command stopped.

## R6 and R7. Checks and guidance

Disposable Git projects exercise handoff, concurrent items, lead and worker
identity, evidence binding and verification in both records layouts. A real
nonzero command checks distinct milestone and final results, including their
logs and tested commits. Provider responses are simulated. CLI help, the
reference guide and the orchestration skill describe the same revision,
decision and retry rules. Installed plugins and existing project settings
remain independent of these source changes.
