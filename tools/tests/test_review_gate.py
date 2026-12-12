"""A named commit never bypasses the current panel."""
import pytest

from swfactory.review_gate import latest_code, require_code
from swfactory.roster import aggregate, report_path, save
from test_roster import CHANGES, CODE, freeze_round, vote


@pytest.mark.parametrize("identity", ["a" * 40, "app@" + "a" * 40 + ", api@" + "b" * 40])
def test_reviewed_commit_override_cannot_skip_peer(tmp_path, identity):
    row = freeze_round(tmp_path, identity=identity)
    vote(tmp_path, row)
    save(tmp_path, row, f"VERDICT: PASS\nCommit: {identity}\n")
    with pytest.raises(ValueError, match="INCOMPLETE"):
        require_code(tmp_path, [CODE], 5, identity)
    vote(tmp_path, row, CODE, "second")
    with pytest.raises(ValueError, match="stale"):
        require_code(tmp_path, [CODE], 5)
    save(tmp_path, row, aggregate(tmp_path, row, [CODE])[1])
    assert require_code(tmp_path, [CODE], 5, identity).commit == identity
    with pytest.raises(ValueError):
        require_code(tmp_path, [CODE], 5, "b" * 40)
    report_path(tmp_path, row, CODE, "second").unlink()
    with pytest.raises(ValueError, match="INCOMPLETE"):
        require_code(tmp_path, [CODE], 5, identity, accepted=True)


def test_no_fallback_to_old_pass(tmp_path):
    old = freeze_round(tmp_path, artifact="M1-T2", mode=None)
    vote(tmp_path, old)
    save(tmp_path, old, aggregate(tmp_path, old, [CODE])[1])
    freeze_round(tmp_path, artifact="M1-T10", mode=None)
    freeze_round(tmp_path, artifact="spec", mode=None)
    assert latest_code(tmp_path)["artifact"] == "M1-T10"
    with pytest.raises(ValueError, match="INCOMPLETE"):
        require_code(tmp_path, [CODE], 5, old["identity"])


def test_last_round_changes_remains_visible(tmp_path):
    row = freeze_round(tmp_path, mode=None)
    vote(tmp_path, row, data=CHANGES)
    save(tmp_path, row, aggregate(tmp_path, row, [CODE])[1])
    (tmp_path / "reviews/disposition-T1-r1.md").write_text("deferred", encoding="utf-8")
    with pytest.raises(ValueError):
        require_code(tmp_path, [CODE], 1)
    assert require_code(tmp_path, [CODE], 1, accepted=True).verdict == "CHANGES"
