# Plan rules for tasks with known risks

Some kinds of task fail the same way again and again: a gap that was plain before the first review shows up one review round or one tester run at a time. These rules ask the plan to name those gaps up front. The author follows them when writing `plan.md` (orchestrate, Build), the plan's document review checks them, and the task loop holds the task to them (task-loop section 2).

Each rule applies only where its kind of task is in the plan.

## The real thing first (F33)

- **Work over more data than its tests.** An Epic whose product runs over more data than its tests do (the whole data set, a full database, every tile or record) runs one pass at that full scale in its first milestone, and records what fails, before its design depends on the rest. Limits that never show on test-sized data are then found once, early, instead of one at a time at the end.
- **Work that ends in a run on real data.** A Feature or Fix whose last task is a run on real data (a migration, a reseed, a backfill) tries one of the cases it exists to fix, by hand on the real data, as soon as its code can do it and before the scripts and the run are built on it, and records what it met.
- **A new test against a real system.** A task that adds an integration or end-to-end test (a row in a test lane that runs against a real service, cluster or engine) runs that test by hand once, as soon as it can run and before its first review, and records what it met. Its mistakes then show up together, not one long tester run at a time.
- **A test that checks an action.** A test that checks an action (a load, a reset, a switch, a save) states, before its first review, for each claim it makes, what proves it on a real system and what a broken or stale system would show instead (an acknowledgement taken for the outcome, a no-op from a count that was already right, a later sample, an earlier run's state). Each of those gets a self-test case, so the test cannot pass on a system where the action did nothing, and the test puts back anything it changes when it exits.

## Mirrors of another system (F34)

A task whose script, stub, fake or test decides something the way another system decides it (another program's rule, a library's lookup, a server's validation) lists, before its first review, every branch of that system's code it mirrors, with the file and line, and cites it in the code. Each branch gets a test case, so a missing branch shows up before review rather than one per round. A stub that only mirrors the script under test, rather than the other system's code, proves nothing about the interface between them.

## Clients with requests in flight (F35)

- **A store or cache with requests in flight.** A task that adds a store, cache or view model whose answers arrive asynchronously lists every input the answer depends on (the record, the user's settings, the selection, a newer request for the same thing), and says, for each, what happens to an answer that arrives after that input changed. Each case gets a test.
- **A client that moves to a receipt and a poll.** A task that moves a client (a script, a sample, a user interface) from a direct answer to a receipt or a job (accepted now, polled later) lists these timing cases and says what the client does in each, with a test for each:
  - a poll read that fails or times out;
  - the overall deadline against a read still in flight;
  - another caller's write between a read and a write;
  - a write that was applied but whose answer was lost;
  - an earlier attempt still settling when a new one starts.
