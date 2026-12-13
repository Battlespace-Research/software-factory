# Efficient review and verification

Repeated broad tests and separate reviews can check the same code several times while leaving the owner to reconcile overlapping reports. The factory gives the lead a way to account for coverage and reuse without changing who approves the work.

## Keep every step visible

A review group consists of numbered steps in one task. The lead chooses independent tasks for independent risks. Effort ranges from lightweight for a single low-risk change to comprehensive for high or uncertain risk. Comprehensive work needs cross-component checks. Existing tracks and project controls remain in force.

The read-only [selection command](../guide/reference.md#review-groups) compares every target with its group start. It keeps matched checks and all step acceptance checks. Every changed path needs a step and a focus mapping. A coverage gap broadens testing. Even complete mappings only replace routine quick checks with explicit permission for the item. Mappings cannot prove dependency coverage, so the lead checks them against the actual diff. The target is part of a check's identity.

## One candidate, two independent results

The host retains control of scheduling. Review and testing can overlap with private scratch space, separate outputs and no resource conflict. Both jobs see the same frozen commits, selection and criteria. The lead compares the regenerated selection and actual evidence before closing any step. A changed candidate needs fresh evidence.

The [findings view](../guide/reference.md#review-findings) joins duplicate observations without losing raw reports, severity, authority or dissent. A visible advisory blocker stays advisory. The owner decides what to queue.

## Reuse only a complete full pass

[Opt-in verification reuse](../guide/reference.md#reusing-a-passing-full-suite) separates a successful suite from other gate decisions. For example, fixing a missing spot check can leave every tested input unchanged. The gate still requires a real spot check and current permissions and review.

Under the item lock the gate compares the exact project, targets, commits, commands, configuration, rules, factory, host, interpreter and declared external versions. It checks product cleanliness, excludes work records and checks nested targets separately. Any fresh run retires earlier credit first. A stable opt-in full pass writes its original evidence and publishes a checksummed receipt last. Inputs are checked again before publication. Reuse cites the original report without minting another pass.

These checks rely on trusted local records and accurate version declarations. Missing or uncertain evidence calls for a fresh run. The owner retains the merge decision.
