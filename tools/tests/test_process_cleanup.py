"""The command outcome survives failures in Windows job cleanup, on every test host."""
import os
import subprocess
import sys
from types import SimpleNamespace

import pytest

from swfactory import adapters
from test_adapters import lens, partial_of


def simulate_job(monkeypatch, interruption, failures):
    events = []

    def attempt(name):
        events.append(name)
        if name in failures:
            raise OSError(f"{name} denied")

    class Process:
        returncode = 0

        def __init__(self, *args, **kwargs):
            attempt("start")

        def communicate(self, data=None, timeout=None):
            if data is not None and interruption is not None:
                raise interruption
            attempt("drain")
            return b"VERDICT: PASS", b"diagnostic"

        def kill(self):
            attempt("kill")

        def wait(self, timeout):
            attempt("wait")

    job = SimpleNamespace(stop=lambda: attempt("stop"), close=lambda: attempt("close"))
    windows = SimpleNamespace(CommandJob=lambda proc: job, launcher=lambda argv: argv)
    monkeypatch.setitem(sys.modules, "swfactory.windows_job", windows)
    monkeypatch.setattr(adapters, "os", SimpleNamespace(name="nt", environ=os.environ))
    monkeypatch.setattr(subprocess, "Popen", Process)
    return events


@pytest.mark.parametrize("cause", ["timeout", "keyboard", "exit"])
@pytest.mark.parametrize("errors", [("stop",), ("stop", "kill", "drain", "wait", "close"), ()])
def test_stop_failure(tmp_path, table, fake_cli, monkeypatch, capsys, cause, errors):
    role, inv, output = lens(table, tmp_path, role="lens-correctness")
    failure = {"timeout": subprocess.TimeoutExpired("review", 2),
               "keyboard": KeyboardInterrupt(), "exit": SystemExit(17)}[cause]
    output.write_text("stale")
    events = simulate_job(monkeypatch, failure, errors)
    if cause == "timeout":
        result = adapters.run_invocation(inv, role, "review", output, timeout_s=2)
        assert not result.ok and result.exit_code is None
        diagnostic = result.stderr_tail
        assert "timed out" in diagnostic
        drain = "drain"
    else:
        with pytest.raises(type(failure)) as exc:
            adapters.run_invocation(inv, role, "review", output)
        assert exc.value is failure
        diagnostic = capsys.readouterr().err
        drain = "wait"
    assert events == ["start", "stop", "kill", drain, "close"]
    assert "cannot start" not in diagnostic
    for stage in set(events).intersection(errors):
        assert f"{stage} denied" in diagnostic
    assert ("cleanup" in diagnostic.lower()) == bool(errors)
    assert not output.exists() and not partial_of(output).exists()


@pytest.mark.parametrize("stage", ["start", "close"])
def test_process_error(tmp_path, table, fake_cli, monkeypatch, stage):
    role, inv, output = lens(table, tmp_path, role="lens-correctness")
    simulate_job(monkeypatch, None, [stage])
    result = adapters.run_invocation(inv, role, "review", output)
    assert not result.ok and f"{stage} denied" in result.stderr_tail
    assert ("cannot start" in result.stderr_tail) == (stage == "start")
    assert not output.exists() and not partial_of(output).exists()


@pytest.mark.skipif(os.name != "nt", reason="uses the Win32 job API")
def test_close_reports_failed_handle_release(monkeypatch):
    from swfactory import windows_job

    job = object.__new__(windows_job.CommandJob)
    job.handle = 123
    monkeypatch.setattr(windows_job, "_close", lambda handle: False)
    with pytest.raises(OSError):
        job.close()
