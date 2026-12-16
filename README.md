# Software Factory

A reusable way for BSI teams to take work from an idea to running software with AI agents. It runs in **Claude Code** and in **Codex** (CLI and the ChatGPT desktop app), lets one model drive another, and scales from a one-session bug fix to a multi-week epic.

> **Status: version 1 core built and merged; not yet piloted.** Built: the `sw-factory` command, the skills for project setup, triage, the work-item orchestrator, the task loop, the review panel and the merge gate, the reviewer and tester subagents and prompts, the role table and the plugin manifests. Its tests pass on Windows and Linux, and a rehearsal on a sample app ran a Fix from setup to a passing merge gate with real Codex reviews ([results](docs/acceptance/2026-10-20-v1-rehearsal-results.md)). Next come the owner-attended runs in each host ([checklist](docs/acceptance/v1-checklist.md)) and a first real project. The sections after Install describe the full [design](docs/specs/2026-10-20-software-factory-design.md), with the [tailorable guidelines](docs/specs/2026-12-01-tailorable-guidelines-design.md) that made every rule a default and let the records sit beside the project (see also the [decision log](docs/decisions.md)); the [repository layout](#repository-layout) says which parts exist today. The figures below come from the [factory map](docs/map/factory-map.html), which you can open locally in a browser.

## Install

The short version; the [install guide](docs/guide/install.md) has the prerequisites, every command and the third-party skills to add.

1. Clone this repository and install the `sw-factory` command from it with `pipx install -e tools` (the install guide has other ways; don't put a virtual environment's folder on your PATH), then check `sw-factory --version`.
2. Claude Code: `claude plugin marketplace add Battlespace-Research/software-factory`, then `claude plugin install bsri-sw-factory@bsri-factory`.
3. Codex: `codex plugin marketplace add Battlespace-Research/software-factory`, then `codex plugin add bsri-sw-factory@bsri-factory`.
4. Install the third-party skills, then check both hosts with `sw-factory skills check --host claude` and `sw-factory skills check --host codex`.

Working on two machines? The [multi-machine guide](docs/guide/multi-machine.md) explains how to reserve work IDs, branches and shared resources through a Git remote. Coordination is opt-in.

## Quick start

You drive the factory by talking to Claude Code or Codex in your project. Open a session at the root of the project's repository, with no uncommitted changes, then:

1. **Set up the project, once.** Say *"Set up this repository for the software factory."* Or pick the skill: in Claude Code, type `/` and choose `bsri-sw-factory:setup-project`; in Codex, type `$` and choose `bsri-sw-factory:setup-project`. It asks you one question at a time (where the records live, verify commands, approvers, branching), shows every file it made, and commits on a `sw-factory/setup` branch once you approve. You merge that branch. If you choose to keep the records beside the project, it commits them in a git repo of their own instead, and nothing is merged into the product.
2. **Bring it work.** Say *"Triage this for the factory: the range-ring label shows m for values in km."* It proposes a track (Fix, Feature or Epic) with its reason, opens a work item, and writes the ticket or intent for you to approve.
3. **Approve in chat.** At each checkpoint it asks one question. Reply *"Approved"* and your exact words are recorded with the commit you approved; or say what to change, and it changes it and asks again.
4. **Let it run.** It writes a failing test first, fixes, runs your verify command, has reviewers from the other vendor check the change (Claude Code calls Codex; Codex calls Claude), and runs the merge gate. It stops for you at every hard stop, such as anything that touches the main branch, credentials or new dependencies.
5. **You merge.** When the gate passes it gives you what changed, the review results, the verify output and the merge commands. A person always merges.

To see where any piece of work stands, ask the agent, or run `sw-factory work status <ID>`. [Using the factory](docs/guide/using-the-factory.md) walks through all of this in detail, including Features, review and auto modes, and where every file lives. The [command reference](docs/guide/reference.md) lists every skill and every `sw-factory` command.

## Why it exists

An earlier multi-model project at BSI ran on a disciplined runbook:
- grilling interviews that produce numbered decisions;
- a reviewed spec and plan;
- a loop for each task, in which Claude implements, a GPT model reviews through Codex, and a Claude tester verifies.

It worked, but it lived in one project's runbook, one person's scripts and one agent's memory. The factory packages that process so any project can use it, and corrects the problems that project ran into.

It also plans for change. Models get replaced often, so every model is named in exactly one place, and swapping one is a one-line edit you can check.

## Principles

- **Six stages, aligned with the [Claude Academy AI-Native SDLC Playbook](https://academy.claude.com/courses/ai-native-sdlc-playbook):** Plan, Design, Build, Test, Deploy, Maintain.
- **Every rule is a default.** A project's `TAILORING.md` and your word in chat can bend any step; the factory logs the change and asks once whether to keep it as the project's default. The `sw-factory` command warns about a departure instead of refusing.
- **It runs when you ask.** The skills start when you ask for the factory, not whenever a bug or an idea comes up in a project that has it set up.
- **Each stage ends by committing a file,** and that commit starts the next stage.
- **A person signs off at each stage, by default.** An agent never approves or merges its own work.
- **Work state is plain files in git:** in the project's own repo, or in a records repo beside it that the product never tracks. GitHub issues are an optional mirror.
- **Models are bound to roles in one table,** never hard-coded in skills, prompts or scripts.
- **The right amount of process for the size of the work.** A fix is not an epic.
- **You can always see where things stand,** through a map of the factory and a dashboard of the work.

## The lifecycle

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/map/figures/lifecycle-dark.svg">
  <img alt="Six stages from Plan to Maintain. Each stage lists the file it commits, the person who signs off, and the third-party skills it uses. Maintain feeds new intent back into Plan." src="docs/map/figures/lifecycle.svg">
</picture>

| Stage | What happens | Commits | Who signs off |
|---|---|---|---|
| **Plan** | Research, then a grilling interview, one question at a time | `intent.md`, `decisions.md` | The owner accepts the intent |
| **Design** | Spec, reviewed by one Claude and one GPT reviewer | `spec.md`, `reviews/` | The owner approves the spec |
| **Build** | Plan, reviewed by the other vendor's model, then the task loop for every task | `plan.md`, commits | The owner accepts the plan |
| **Test** | Each task's quick verify and acceptance check, run by an independent tester; the full verify once per item; milestone demos | Verify output, `demo/` | The owner reviews the demo |
| **Deploy** | Merge gate, then release: desktop installer and/or Helm | Changelog, release record | A person merges and releases |
| **Maintain** | Signals checked against normal ranges, plus a retro at close | New `intent.md`, lessons | Whoever is on call triages |

## Three tracks

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/map/figures/tracks-dark.svg">
  <img alt="Triage routes work to the Epic, Feature or Fix track. Epic runs every stage in full, Feature lightens planning and design, and Fix skips design and starts from a failing test." src="docs/map/figures/tracks.svg">
</picture>

Triage uses scope, complexity and dependencies to choose the smallest track that fits. The merge gate reports additions and deletions on all tracks. Projects can opt into a line limit with `merge.size_cap`.
- **Fix:** one session, one task. Write a failing test first, then fix it, review it and merge it.
- **Feature:** up to about five tasks. It gets a short grill, a mini-spec and plan mode.
- **Epic:** milestones, many sessions and the full process.

When work outgrows its track, it steps up and keeps its history.

## The task loop

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/map/figures/task-loop-dark.svg">
  <img alt="A task is implemented test-first, verified, reviewed by a panel, fixed and re-reviewed for up to five rounds (two full, then confirmation only), checked by an independent tester, and closed. Findings still open after the last round become Fix follow-ups." src="docs/map/figures/task-loop.svg">
</picture>

Every planned task follows the same loop:
1. Implement test-first.
2. Run the project's verify command.
3. Have the review panel review it.
4. Answer every finding: accepted, modified or declined, with a reason.
5. Get re-reviewed. Rounds 1 and 2 review the whole change; rounds 3 to 5 only confirm that the findings are resolved and the fixes brought in nothing serious. A blocker or major still open after round 5 becomes a Fix follow-up, and the task carries on.
6. An independent tester, who never edits product code, runs the quick verify and the task's own acceptance check. A task that changed only documents needs no tester.
7. Close the task.

"Done" always means pasted verify output, compared with a baseline of known failures rather than with "green". The full verify runs once per work item, at the merge gate (and at each Epic milestone demo); a run that would only repeat a passing run on unchanged code is cited, not run again. Known flaky tests, listed with the Fix that will cure each, do not fail a run, and nor do failures in tests the change cannot reach: they become Fix follow-ups.

## The review panel

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/map/figures/review-panel-dark.svg">
  <img alt="A change is reviewed in parallel for correctness, security, maintainability and spec compliance. The findings are combined into one verdict, and the result goes to the tester, back for fixes, or into follow-up tickets." src="docs/map/figures/review-panel.svg">
</picture>

Reviewers work in parallel, each with one lens and a checklist from the project's `REVIEW.md`:
- **Correctness**
- **Security**
- **Maintainability**
- **Spec compliance**

At least one lens comes from the other vendor than the author: by default correctness, which every task of every track gets.

Each reviewer:
- writes its verdict on the first line of its review file;
- reads the code before reading the implementer's summary;
- re-checks its own earlier findings in the next round.

A blocker or major finding from any lens sends the task back, but only one that names its failure case: the input or sequence that triggers it, who meets it in normal use, and what goes wrong. Anything less is a minor. The implementer weighs each finding rather than accepting them all, and declines hardening the spec does not ask for. Maintainability findings alone never block; they become follow-up tickets.

### Which reviewers run on each track

| Track | Correctness | Security | Maintainability | Spec compliance |
|---|---|---|---|---|
| Fix | every task | — | — | — |
| Feature | every task | tasks that touch a security surface (a network surface, authentication, secrets, outside input, containers, deployment charts) | tasks that change more than 300 lines of code (tests and documents not counted) | the last task, over the whole item against its spec |
| Epic | every task | every task | each milestone's last task, over the whole milestone | every task |

Rounds 1 and 2 run the lenses in full; from round 2 a lens that passed is not run again, and rounds 3 to 5 only confirm the fixes. The review prompts say which kind of round it is.

Each lens is one reviewer. How it runs depends on the host, the app the factory runs in; the table assumes the host's own model wrote the change, as it normally does:

| Lens | Who runs it by default | On a Claude Code host | On a Codex host | Reference skill it reads |
|---|---|---|---|---|
| Correctness | a model from the other vendor than the author | `codex exec` | `claude -p` | `tdd` |
| Security | a model from the other vendor than the author | `codex exec` | `claude -p` | none |
| Maintainability | a model from the same vendor as the author | the `bsri-sw-factory:lens-reviewer` subagent | `codex exec` | `codebase-design` |
| Spec compliance | a model from the same vendor as the author | the `bsri-sw-factory:lens-reviewer` subagent | `codex exec` | `domain-modeling`, when the project has a `CONTEXT.md` or ADRs |

A reviewer reads its reference skill, one of Matt Pocock's, as guidance for its lens: `tdd` to judge whether the tests really prove the change, `codebase-design` for the deep-module vocabulary that makes maintainability findings concrete, and `domain-modeling` for checking the change against the project's own glossaries and decision records, which the spec reviewer is given whenever the project has them. The factory inlines the skill's text (its `SKILL.md` and the notes listed for it in `config/skills.yaml`) into the reviewer's prompt, so every reviewer gets it whichever way it runs, and the review's provenance stamp records which skill text it got (`reference=tdd sha256:…`). Only skills installed for your user count, never a project's own copy. The reviewer never runs the skill: it follows none of its steps, runs none of its commands, spawns no agents and writes no files because of it, and replies with the same review format. If the skill is not installed, the reviewer is told so and reviews without it.

These are the defaults. Each project sets the lenses of each track in its `REVIEW.md` (under `tracks:`, with `when:` for the lenses that run only on some tasks), and the models come from `config/roles.yaml` (see [Roles and models](#roles-and-models)).

## Roles and models

Every model is bound to a role in one file, `config/roles.yaml`, and a project can override any binding. "Other vendor" is resolved relative to whoever wrote the work, so the rule still holds when Codex is the host and GPT writes the code. Today's defaults:

| Role | Default | Runs as |
|---|---|---|
| Interviewer, spec and plan author | Fable 5.1 · xhigh | main session |
| Researcher | Sonnet 5.5 · high | read-only subagent |
| Document reviewers A / B | Opus 5.5 · xhigh / GPT-6-Astra · xhigh | subagent / `codex exec`, read-only |
| Implementer | Opus 5.5 · xhigh | main session |
| Lens reviewers: correctness, security | GPT-6.1-Sol · xhigh (other vendor) | `codex exec`, read-only |
| Lens reviewers: maintainability / spec | Sonnet 5.5 · high / Opus 5.5 · high | subagents, no edits |
| Tester | Sonnet 5.5 · high | subagent, no product edits |
| Release checker, triage and on-call | Sonnet 5.5 · high | headless, read-only |

The factory's own **evals** are real past tasks rerun whenever a model, skill or prompt changes. They are how a swap gets checked before it lands.

## How work runs

- **Review mode (default):** the factory pauses for you at the intent, the spec, the plan, each milestone demo and the merge. In between, it runs on its own.
- **Auto mode (opt-in):** checkpoints become notes and the work continues. Only hard stops halt it.
- **Approvals happen in chat.** The factory records your exact words, the time and the commit you approved.
- **Hard stops,** in either mode:
  - anything touching main;
  - deleting data;
  - credentials or licences;
  - installers or admin prompts;
  - purchases;
  - changes to auth, money handling or schemas;
  - new dependencies;
  - production data;
  - business decisions nothing settles.

  A project may add its own or, in its `TAILORING.md`, remove one, and may keep the older stop at the last failed review round (`third-failed-round`); by default, findings still open after the last round become Fix follow-ups instead.
- **Bending the defaults.** Say a step doesn't fit and the factory adapts for that work item at once, says so in one line and logs it; when the change looks worth repeating, it asks once whether to keep it in the project's `TAILORING.md`. When the factory itself would depart from a default in a way that changes what is built, reviewed, tested or approved (a session running another model than its role's, a review or tester it would skip), it puts that to you as a question of its own and keeps to the default until you agree. A minor difference is only logged.
- **Sessions hand off cleanly.** `progress.md` is the resume point, every step commits, and a session hands over near its token budget.

A project set up for the factory chooses where its records live. In the **in-repo** layout (the default) they are committed in the project's own repo:

```
<project>/
  sw-factory.yaml        verify command, tracks, mode, hard stops, deploy paths, signals, role overrides
  REVIEW.md              the review checklist
  TAILORING.md           the project's saved departures from the factory's defaults
  CLAUDE.md/AGENTS.md    a short factory section
  sw-factory/work/<ID>/  intent, decisions, spec, plan, progress, reviews, approvals, demo, retro
```

In the **beside** layout they live in a records home: a folder that is its own git repo, inside the product folder but never tracked by it. Work happens in place in the product's own repos (the root repo, a submodule, or several), each on a local branch per work item:

```
<product>/
  .sw-factory/             the records home: its own git repo, one branch (main), no remote
    sw-factory.yaml        the same settings, plus targets: each product repo's own verify commands, base and builds
    REVIEW.md
    TAILORING.md
    sw-factory/work/<ID>/  the same files, plus targets.yaml: each repo's branch, base and start commit
```

What lands in the product is a line in its local `.git/info/exclude`, which git never commits, and what the work itself produces: the product code, and a Feature's design note in the repo's own documentation. Product commits have plain messages in the repo's own style, with no factory trailers. The factory never pushes them: you merge each repo's branch and push.

## Deploy and Maintain

There are two release paths, and a project can use either or both:
- **Desktop installer:**
  1. Build and sign it in CI.
  2. Smoke-test it.
  3. Publish it to beta.
  4. You promote it to stable.
  5. Rollback re-publishes the previous installer.
- **Kubernetes with Helm:**
  1. Lint and policy-check the chart.
  2. Deploy to dev automatically.
  3. Deploy to staging and prod only with your approval.
  4. Agents never hold standing production credentials.
  5. Rollback is rehearsed every release.

In **Maintain**, each signal has a normal range, and anything outside it becomes a draft intent for triage. Every piece of work ends with a retro, and repeat mistakes become proposed additions to the project's `CLAUDE.md`, `REVIEW.md` or skills, where the whole team benefits. With the records beside the project, lessons go only to the records home (`TAILORING.md`, `REVIEW.md` or the lessons list), never into the product's files.

## The dashboard

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/dashboard/screens/dashboard-dark.png">
  <img alt="Dashboard template with sample data: items that need you, key numbers, the work board by stage, and the selected item's detail." src="docs/dashboard/screens/dashboard-light.png">
</picture>

The dashboard is rebuilt at every checkpoint and task close from the project's factory files, git, CI and release records. The template above uses made-up sample data. Its panels:
- what needs you;
- key numbers;
- work by stage;
- the selected item's gates, milestones, current task and per-lens review results;
- quality against the baseline;
- delivery for the desktop installer and Helm, with DORA metrics;
- factory health, using the playbook's indicators;
- which model fills each role;
- recent activity.

The dashboard is never the source of truth: every number traces back to a file or a record.

## Third-party skills

The factory calls installed skills rather than copying them. It checks they are present before a run and names a fallback for each. The [install guide](docs/guide/install.md) says which are required and how to install them.

| Stage | Skills | Source |
|---|---|---|
| Plan | `grilling`, `research`, `domain-modeling`, `last30days` | Matt Pocock skills, last30days |
| Design | `to-spec`, `codebase-design`, `diagram-design` | Matt Pocock skills, Cathryn Lavery |
| Build | `writing-plans`, `subagent-driven-development`, `to-tickets`, `wayfinder`, `implement`, `tdd` | superpowers, Matt Pocock skills |
| Test | `tdd`, `diagnosing-bugs`, `verification-before-completion` | Matt Pocock skills, superpowers |
| Review panel (Build) | `code-review`; reference skills `tdd`, `codebase-design`, `domain-modeling`; `security-review` | Matt Pocock skills, Claude Code |
| Deploy | `code-review`, `security-review`, `deploy-checklist` | Matt Pocock skills, Claude Code, Anthropic engineering plugin |
| Maintain | `triage`, `incident-response` | Matt Pocock skills, Anthropic engineering plugin |
| Any | `handoff` | Matt Pocock skills |

## Repository layout

What exists today. The factory is one plugin, `bsri-sw-factory`, with a Claude Code manifest and a Codex manifest that share one `skills/` folder:

```
.claude-plugin/    the Claude Code plugin manifest and its marketplace (bsri-factory)
.codex-plugin/     the Codex plugin manifest
.agents/plugins/   the Codex marketplace (bsri-factory)
skills/            the factory skills: setup-project, intake, orchestrate, task-loop, review-panel, merge-gate
agents/            Claude Code subagents: lens-reviewer, doc-reviewer, tester, researcher
prompts/           the four review lenses, the document review and the tester brief
schemas/           the JSON schema of a review
config/            roles.yaml (the role table, the one file that names models) and skills.yaml (third-party skills)
templates/         project/ (what setup creates in a project) and work/ (a new work item's files, per track)
tools/             the sw-factory command (Python package swfactory) and its tests
examples/          sample-app, the small project with a planted bug that the acceptance run works on
docs/
  guide/           the install guide, the walkthrough and the command reference
  acceptance/      the v1 acceptance checklist and the results of each run
  specs/           the design, and the changes made to it since
  plans/           the implementation plan
  decisions.md     the decision log (F-rows, append-only)
  map/             the factory map (HTML) and the exported figures
  dashboard/       the dashboard template and screenshots
```

Not built yet, per the design: the dashboard and map generators, the Deploy, Maintain, dashboard and evals skills, and `evals/`.

## Roadmap

1. Owner approves the design. **Done** (F15).
2. Implementation plan. **Done:** [plan 1 of 4](docs/plans/2026-10-20-factory-core-v1.md), the core, is written.
3. Version 1: project setup, triage, the Fix and Feature tracks, the review panel, the role table and host adapters, tested on a small sample repo. **Built and merged:** reviewed task by task and as a whole, tested on Windows and Linux, and rehearsed from the command line on the sample repo ([results](docs/acceptance/2026-10-20-v1-rehearsal-results.md)). The owner-attended run in both hosts ([checklist](docs/acceptance/v1-checklist.md)) is next.
4. Pilot on a real project, chosen later.
5. The Epic track and the dashboard generator.
6. Deploy paths (desktop installer and Helm) and Maintain.
7. Factory evals in CI. (Hooks that enforce the rules are off the roadmap: every rule is now a default, F47.)

## Sources and credits

- The runbook and lessons of an earlier multi-model BSI project.
- Claude Academy, [AI-Native SDLC Playbook](https://academy.claude.com/courses/ai-native-sdlc-playbook).
- [zazencodes software factory](https://github.com/zazencodes/zazencodes-season-3/tree/main/src/software-factory-claude-code): ideas only, since it has no license.
- [super-board](https://github.com/EricTechPro/super-board) (MIT).
- Figures drawn with the [diagram-design](https://github.com/cathrynlavery/diagram-design) skill.

Internal to BSRI (Battlespace-Research) and proprietary; the plugin manifests say `Proprietary`. No open-source license has been chosen.
