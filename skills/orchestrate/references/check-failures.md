# Timing and environment discrepancies

At the first discrepancy, before repeated runs or extended infrastructure work,
the lead assesses product risk. Record it in `progress.md` at the first permitted write after any frozen run. Keep the original command,
revision, environment, exit code, output and verdict. Which requirement is at
risk? What would a user or another client observe? What evidence separates a
product failure from a limit of the measurement? Keep any configured independent
failure assessment and retry rules.

- **Product risk or unknown cause.** Keep the affected criterion open. Investigate
  the smallest case that could show the failure. Treat a promised deadline, a
  possible race, lost data, safety or security impact as product risk. Host load
  or a passing rerun alone cannot rule it out.
- **Only measurement precision is in doubt.** Show what limits the observation,
  such as a client polling more slowly than the tolerance. Check the same rule
  deterministically at its boundaries and exercise the real workflow under
  representative conditions. Keep all functional checks. If either kind of
  evidence is missing or conflicts, the risk is still open.

For example, advance a controlled clock through a lock's specified expiry.
Check that a competing client is denied just before expiry and can acquire at
expiry. With two real clients, demonstrate exclusion while held and acquisition
after expiry. A late poll can hide the instant of release. If client-visible
latency is promised, measure that too.

Once the evidence isolates a measurement problem, move optional precision
work to a follow-up and continue the prototype. For a **required** check, get
explicit owner authorization before deferring or replacing it, even in auto
mode. Until then continue only independent work already allowed. Record the
owner's decision in `decisions.md`.

For either follow-up, name the check and assignee in `follow-ups.md`, link the
evidence and describe the remaining risk. Specify where and how to rerun it
and the milestone or event that requires a fresh check. Reopen the assessment
immediately if product risk appears.

Keep the original failure visible. Never turn a deferral into a PASS, mark a test
flaky on this basis or weaken a threshold to proceed. Apply the [amendment
procedure](checkpoints.md#changes-after-approval) to changed acceptance criteria.
Require the applicable checks on the approved scope, independent testing, review,
approvals and merge gate before claiming completion.
