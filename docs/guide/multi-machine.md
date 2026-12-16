# Working on two machines

Use this when two independent Git clones need to agree on who owns a work
item, a branch or a shared resource. One Git remote holds a small registry.
The default remains local. No server process, webhook, API token or timer is
required.

## Try the package without changing a running factory

On each Windows machine extract the same factory source archive into a
separate directory. In PowerShell, from the directory containing `tools`,
use Python 3.11 or newer and Git. These commands keep the new executable
out of the system PATH.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e .\tools
$env:FACTORY_HOME = (Get-Location).Path
$factory = Join-Path $env:FACTORY_HOME '.venv\Scripts\sw-factory.exe'
& $factory coordination --help
```

In this terminal use `& $factory` in place of `sw-factory` in the examples,
even after changing to the project directory. Check the command's help on
both machines and verify version 0.7.0 or later.
The isolated installation does not update installed agent plugins or custom launchers.
For normal installation follow the [install guide](install.md).

## Enable once per project

1. Stop and reconcile existing writers. Make sure both machines have the
   updated factory. Check `sw-factory coordination --help` on each. An old
   client can ignore the new setting.
2. Choose one shared, writable Git remote on the **records repository**.
   In the beside layout this is the repository containing the work records.
   Both clones must resolve the configured name to the same repository.
   Each clone needs one identical fetch and push URL for that name. Check
   with `git remote get-url origin` and `git remote get-url --push origin`.
3. Check existing work IDs, including unpublished work, before assigning new
   ones. Initialize from a current checkout that sees all existing work.
   Resolve pre-existing collisions first. Include this top-level entry in
   the project's `sw-factory.yaml` on every work branch.

   ```yaml
   coordination:
     remote: origin
   ```

4. With permission to publish the registry on that remote, run
   `sw-factory coordination init` **once**. The command seeds each track from
   local factory IDs, live factory branch names and the remote base and
   configured work branch. Include a custom work branch in the initial
   checkout if it holds records unseen elsewhere. Initialization refuses an
   existing registry. Never repeat it to clear a conflict or missing ref.
5. On each machine run `sw-factory coordination status` and confirm the same
   counters and claims. In PowerShell set a short public alias for each
   terminal, for example `$env:SW_FACTORY_MACHINE = "desk"` on one machine and
   `$env:SW_FACTORY_MACHINE = "laptop"` on the other. Avoid personal data.

The registry is an independent history at `refs/heads/sw-factory-coordination`.
Keep it out of merges, branch cleanup, builds and deployments. Allow ordinary
append-only updates and protect it from deletion or history rewrites. This
feature uses the remote's existing Git authentication. All participants must
trust writers to that repository. It coordinates cooperating clients. It
cannot stop a manual Git push, an old client or someone editing files directly.

## Two jobs at once

Choose distinct items **and** authorized branches. For example, one machine
could own FEA-12 on a drawing branch and the other FEA-13 on a search branch.
The same branch is exclusive even for different items. A single-branch
project still needs its owner's agreement before parallel work on separate
branches. A project with a custom lead launcher must include the checks
below when starting or resuming on each machine.

Use `sw-factory work new` as usual. It reserves the next number across
participating clones before creating local files. Skipped numbers after
a failed local operation are intentional. For single-branch and beside
projects the records branch is reserved during intake. In the beside layout
the work claim reserves the planned per-item target branch across target
start, check and finish. Follow the existing target checks before editing.

Use `--resource` once for each scarce resource the job will occupy.
Examples include `--resource linux-build` and `--resource shared-map-module`.
Agree on exact labels. Labels are case-sensitive and accept letters, digits,
dots, hyphens and underscores, starting with a letter or digit. They stay
exclusive until release. The factory cannot detect users outside this
protocol. A failed acquisition reserves nothing. Use separate terminals
for separate runs and keep the returned run ID private.

### Factory-managed sessions

For projects with `orchestration.ownership: true`, normal session commands
manage both layers. Use the actual host and session identifier.

```powershell
$env:SW_FACTORY_SESSION = $env:CODEX_THREAD_ID
$lead = sw-factory session acquire FEA-12 --host codex --session $env:SW_FACTORY_SESSION --resource linux-build | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$lead.run) { throw "Claim failed" }
$env:SW_FACTORY_RUN = $lead.run
sw-factory session check FEA-12
if ($LASTEXITCODE -ne 0) { throw "Stop work" }
```

Repeat the check before edits, dispatches, commits and pushes. Session
checks validate local worker identity and the lead's shared ownership.
A separate worker keeps its own run ID. Use `session status` for the local
handoff and `coordination status` for the shared list.

Drain the workers and commands. Commit and publish authorized work and the
handoff in the normal records repository. Then release.

```powershell
sw-factory session release FEA-12 --note "Implementation finished. Review is next."
```

The local handoff snapshot remains local. The next machine must fetch the
product and records, check the correct branch and revisions, and inspect
outstanding work before acquiring its own session.

### Project-specific launchers

For a project with its own orchestration script, omit the factory
`orchestration` block. Keep its existing local checks. Integrate these shared
checks alongside them. A custom launcher must stop if either check fails.
If it creates a temporary role configuration, avoid pointing the coordination
remote at a temporary directory. Acquire from the real project after selecting
the authorized work branch, before any changes.

```powershell
$claim = sw-factory coordination acquire FEA-12 --machine desk --resource linux-build | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or !$claim.run) { throw "Claim failed" }
$env:SW_FACTORY_RUN = $claim.run
sw-factory coordination check FEA-12
if ($LASTEXITCODE -ne 0) { throw "Stop work" }
```

For a group on one branch add `--also FIX-9` for each additional work ID.
All items are claimed together or none are. Check individual members as
needed. Release or recover the entire group using the first ID. In a
single-branch project use `acquire intake` before the ID exists. This temporary
name is exclusive across the project. Release it after opening the work
and start a named session for implementation. With
`SW_FACTORY_RUN` set, `work new` attaches newly allocated IDs to that run.
Clear the environment variable when the lead finishes. A stale value
blocks intake.

Repeat before edits, dispatch, publication and local Git operations. Use
external staging for custom reviewer outputs. Pass `--item FEA-12` for
writable role dispatch. After all work has stopped and the handoff is saved,
use `sw-factory coordination release FEA-12`. This does not release a custom
launcher's own local lock. If a project uses the factory's orchestration
block, enable its ownership setting and use the session commands instead.

## Interruptions and recovery

- No remote access, missing ref, invalid contents or stale claim means stop.
  Do not fall back to local-only mode. Inspect status after a network error.
  If a push succeeded before a disconnect, an intake number or a claim can
  already be present.
- There is no automatic expiry. After a crash, confirm with the owner that
  the old lead and all workers are stopped. Prefer normal release. In a
  managed session with the original local state, use the existing
  `session recover` procedure with the exact local run ID.
- If the machine is unavailable, inspect `sw-factory coordination status`.
  Use the **public claim ID** displayed for that exact item. Only after
  explicit confirmation and draining work, run
  `sw-factory coordination recover FEA-12 --expected-claim CLAIM_ID --owner-confirmed --drained`.
  Recovery refuses a replacement claim. The old machine will fail its next
  check. Reconcile and recover any stale local session separately before
  reuse. That cleanup leaves the replacement owner intact.
- Claims contain the work ID, branch, machine alias, resource labels, time,
  public claim identifier and a digest of the private run ID. These fields
  remain in Git history. No session transcripts, local snapshots, file
  contents, credentials or handoff notes are copied to the registry.

Each write compares the exact remote tip and appends a child commit. A
competing update causes a bounded reread and retry. The implementation uses
an explicit Git lease to require that parent, including an absent ref at
initialization. It never merges the registry into product branches.
