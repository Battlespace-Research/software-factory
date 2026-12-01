# Flaky tests

Tests known to fail now and then for reasons that have nothing to do with the change under test. Each one has a Fix work item that makes it reliable.

**The contract.** A failure of a test listed here, in any run (a task's tester, an Epic milestone demo, the merge gate's full verify), is disregarded: the report names the test and this list, and the run counts as passing when nothing else failed. A test goes on the list when its Fix item opens, and comes off when that Fix closes. The Fix asks for 10 passing runs in a row, not more.

A failure that is not on this list is a failure, unless the change cannot reach the test at all (the task-loop skill says when).

| Test | Fails how | Fix item | Listed on |
|------|-----------|----------|-----------|
