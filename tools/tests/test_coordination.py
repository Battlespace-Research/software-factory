"""Cross-clone behavior through a real Git remote. Never use the developer's origin."""
from concurrent.futures import ThreadPoolExecutor
import json

import pytest

from swfactory.gitutil import run_git
from swfactory.sessions import Refused


@pytest.fixture
def pair(tmp_path):
    from swfactory.coordination import Registry

    run_git(tmp_path, "init", "--bare", "-q", "server")
    result = []
    for name in ("a", "b"):
        run_git(tmp_path, "init", "-q", "-b", name, name)
        repo = tmp_path / name
        run_git(repo, "remote", "add", "origin", str(tmp_path / "server"))
        result.append(Registry(repo, "origin"))
    result[0].initialize({"FEA": 7, "FIX": 1, "EPIC": 0})
    return result


def test_simultaneous_claims_have_one_winner_and_no_secret_in_git(pair):
    def compete(registry):
        try:
            return registry.acquire("FEA-5", "desk", ["linux-1"], "test-private-run")
        except Refused:
            return None
    with ThreadPoolExecutor(2) as pool:
        assert sum(bool(row) for row in pool.map(compete, pair)) == 1
    a, b = pair
    assert a.status() == b.status()
    assert "test-private-run" not in json.dumps(b.status())
    assert run_git(a.repo, "status", "--porcelain") == ""
    assert run_git(a.repo, "ls-remote", "--heads", "origin").count("refs/heads/") == 1


def test_separate_work_shared_resource_and_branch(pair):
    a, b = pair
    claim = a.acquire("FEA-5", "desk", ["linux-1"], "first")
    with pytest.raises(Refused, match="linux-1"):
        b.acquire("FIX-2", "laptop", ["linux-1"], "other")
    with pytest.raises(Refused, match="branch"):
        a.acquire("FIX-2", "desk", [], "other")
    b.acquire("FIX-2", "laptop", [], "second")
    with pytest.raises(Refused):
        b.release("FEA-5", "second")
    a.release("FEA-5", "first")
    a.acquire("FEA-5", "desk", [], "new")
    with pytest.raises(Refused):
        b.recover("FEA-5", claim["id"], confirmed=True, drained=True)
    assert set(b.status()["claims"]) == {"FEA-5", "FIX-2"}


def test_parallel_reservation_and_unreachable_remote(pair):
    with ThreadPoolExecutor(2) as pool:
        ids = list(pool.map(lambda r: r.reserve("FEA", 2), pair))
    assert sorted(ids) == ["FEA-8", "FEA-9"]
    a, b = pair
    assert b.reserve("FIX", 10) == "FIX-10"
    b.acquire("EPIC-7", "laptop", [], "second")
    assert a.reserve("EPIC", 1) == "EPIC-8"
    run_git(b.repo, "remote", "set-url", "origin", str(b.repo / "missing"))
    with pytest.raises(Refused):
        b.check("EPIC-7", "second")
    with pytest.raises(Refused):
        b.reserve("FEA", 8)
    assert "EPIC-7" in a.status()["claims"]
