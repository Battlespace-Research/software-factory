"""Validate a candidate roster before the round is frozen."""
import pytest

from swfactory.roster import aggregate, due, validate_next
from test_roster import ADVICE, BLOCK, CODE, PASS, freeze_round, vote


def test_pending_reviewer_protected_before_freeze(tmp_path):
    first = freeze_round(tmp_path, mode="first")
    vote(tmp_path, first)
    vote(tmp_path, first, CODE, "second", BLOCK)
    row = freeze_round(tmp_path, number=2, mode=None)
    (tmp_path / "assignments/T1/r2.json").unlink()
    with pytest.raises(ValueError, match="second"):
        validate_next(tmp_path, row)


def test_same_reviewer_duplicate_ids_invalid(tmp_path):
    row = freeze_round(tmp_path, mode=None)
    vote(tmp_path, row, data=b'{"verdict":"PASS","findings":['
         b'{"id":"R1","severity":"major","summary":"one"},'
         b'{"id":"R1","severity":"major","summary":"two"}]}')
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "INCOMPLETE"


def test_carry_rechecks_whole_category(tmp_path):
    old = freeze_round(tmp_path, roles=[CODE, ADVICE])
    vote(tmp_path, old)
    peer = vote(tmp_path, old, CODE, "second")
    vote(tmp_path, old, ADVICE)
    row = freeze_round(tmp_path, 2, roles=[CODE, ADVICE])
    assert due(tmp_path, row)[1] == {CODE: 1}
    peer.write_bytes(PASS + b" ")
    assert due(tmp_path, row)[1] == {}


@pytest.mark.parametrize("changed", [False, True])
def test_new_policy_does_not_carry_category(tmp_path, changed):
    old = freeze_round(tmp_path, roles=[CODE, ADVICE], mode=None)
    vote(tmp_path, old)
    options = dict(change={"id": "D1"}, mode="all") if changed else dict(mode=None)
    row = freeze_round(tmp_path, 2, roles=[CODE, ADVICE], **options)
    assert (old["policy"] != row["policy"]) == changed
    assert due(tmp_path, row)[1] == ({} if changed else {CODE: 1})
