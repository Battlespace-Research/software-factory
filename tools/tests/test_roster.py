"""Opt-in panel aggregation. Each report goes through the real attempt lifecycle."""
import json

import pytest

from swfactory.assignments import artifact_dir, digest, members
from swfactory.roster import aggregate, begin_attempt, due, finish_attempt, report_path, save

CODE = "lens-correctness"
ADVICE = "lens-maintainability"
PASS = b"VERDICT: PASS"
CHANGES = b"VERDICT: CHANGES"
BLOCK = b'{"verdict":"PASS","findings":[{"id":"R1","severity":"major","summary":"omission"}]}'
FIXED = b'{"verdict":"PASS","prior":[{"id":"R1","status":"fixed"}]}'


def freeze_round(work, number=1, roles=(CODE,), mode="all", artifact="T1", identity="abc", revision=None, **kw):
    policy = {"roles": {}}
    for role in roles:
        peer = dict(id="second", provider="openai", model="b", effort="high", rounds=mode)
        policy["roles"][role] = dict(resolved=dict(vendor="claude", model="a", effort="high"),
                                     peers=[peer] if mode else [])
    row = dict(version=1, item=work.name, artifact=artifact, identity=identity, revision=revision,
               author="openai", round=number, policy=policy, roster={r: members(policy, r) for r in roles}, **kw)
    row["digest"] = digest(row)
    path = artifact_dir(work, artifact) / f"r{number}.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(row), encoding="utf-8")
    return row


def vote(work, row, role=CODE, reviewer="primary", data=PASS):
    token = begin_attempt(work, row, role, reviewer)
    return finish_attempt(work, row, role, reviewer, token, data)


def test_primary_pass_cannot_hide_peer_changes(tmp_path):
    row = freeze_round(tmp_path)
    vote(tmp_path, row)
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "INCOMPLETE"
    vote(tmp_path, row, CODE, "second", CHANGES)
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "CHANGES"


def test_retry_invalidates_old_vote_and_late_result(tmp_path):
    row = freeze_round(tmp_path, mode=None)
    path = vote(tmp_path, row)
    assert path.name == "T1-r1-correctness.md"
    old = begin_attempt(tmp_path, row, CODE, "primary")
    assert not path.exists() and list((tmp_path / "assignments").rglob("*.md"))
    new = begin_attempt(tmp_path, row, CODE, "primary")
    with pytest.raises(ValueError):
        finish_attempt(tmp_path, row, CODE, "primary", old, PASS)
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "INCOMPLETE"
    finish_attempt(tmp_path, row, CODE, "primary", new, PASS)
    with pytest.raises(ValueError):
        finish_attempt(tmp_path, row, CODE, "primary", new, CHANGES)
    assert path.read_bytes() == PASS
    path.write_bytes(PASS + b"\n")
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "INCOMPLETE"


def test_late_vote_after_round_change(tmp_path):
    row = freeze_round(tmp_path)
    token = begin_attempt(tmp_path, row, CODE, "primary")
    freeze_round(tmp_path, 2)
    with pytest.raises(ValueError):
        finish_attempt(tmp_path, row, CODE, "primary", token, PASS)


def test_advisory_required_and_duplicate_finding_ids_attributed(tmp_path):
    row = freeze_round(tmp_path, roles=(CODE, ADVICE))
    for role in [CODE, ADVICE]:
        vote(tmp_path, row, role, data=BLOCK)
    vote(tmp_path, row, CODE, "second", BLOCK)
    assert aggregate(tmp_path, row, [CODE, ADVICE])[0].verdict == "INCOMPLETE"
    vote(tmp_path, row, ADVICE, "second", CHANGES)
    result, summary = aggregate(tmp_path, row, [CODE, ADVICE])
    assert len(result.follow_ups) == 1
    assert len({name for name, finding in result.blocking if finding.id == "R1"}) == 2
    assert "correctness--second" in summary and "maintainability--second" in summary


@pytest.mark.parametrize("first", [None, b"broken", CHANGES, BLOCK])
def test_first_only_until_resolved(tmp_path, first):
    old = freeze_round(tmp_path, mode="first")
    vote(tmp_path, old)
    if first:
        vote(tmp_path, old, CODE, "second", first)
    row = freeze_round(tmp_path, 2, mode="first")
    vote(tmp_path, row)
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "INCOMPLETE"
    vote(tmp_path, row, CODE, "second")
    if first == BLOCK:
        assert aggregate(tmp_path, row, [CODE])[0].verdict == "CHANGES"
        vote(tmp_path, row, CODE, "second", FIXED)
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "PASS"
    next_row = freeze_round(tmp_path, 3, mode="first")
    assert [m["id"] for m in due(tmp_path, next_row)[0][CODE]] == ["primary"]


def test_policy_change_cannot_silence_open_objection(tmp_path):
    old = freeze_round(tmp_path, mode="first")
    vote(tmp_path, old)
    vote(tmp_path, old, CODE, "second", CHANGES)
    row = freeze_round(tmp_path, 2, mode=None, change={"id": "D01"})
    with pytest.raises(ValueError, match="second"):
        due(tmp_path, row)


@pytest.mark.parametrize("fresh", [False, True])
def test_category_carry_is_all_or_nothing(tmp_path, fresh):
    roles = (CODE, ADVICE)
    old = freeze_round(tmp_path, roles=roles)
    vote(tmp_path, old)
    vote(tmp_path, old, CODE, "second", BLOCK)
    vote(tmp_path, old, ADVICE)
    vote(tmp_path, old, ADVICE, "second", CHANGES)
    row = freeze_round(tmp_path, 2, roles, fresh=fresh)
    run, carried = due(tmp_path, row)
    assert carried == ({} if fresh else {ADVICE: 1})
    assert len(run[CODE]) == 2
    vote(tmp_path, row)
    vote(tmp_path, row, CODE, "second", FIXED)
    assert aggregate(tmp_path, row, list(roles))[0].verdict == ("INCOMPLETE" if fresh else "PASS")
    assert aggregate(tmp_path, row, list(roles), fresh=True)[0].verdict == "INCOMPLETE"


def test_uncredited_or_missing_role_incomplete(tmp_path):
    row = freeze_round(tmp_path)
    vote(tmp_path, row)
    report_path(tmp_path, row, CODE, "second").write_bytes(PASS)
    assert aggregate(tmp_path, row, [CODE])[0].verdict == "INCOMPLETE"
    vote(tmp_path, row, CODE, "second")
    assert aggregate(tmp_path, row, [CODE, ADVICE])[0].verdict == "INCOMPLETE"
    result, summary = aggregate(tmp_path, row, [CODE])
    assert result.verdict == "PASS"
    assert save(tmp_path, row, summary).read_text(encoding="utf-8") == summary


def test_stale_slot_marker_cannot_strand_a_retry(tmp_path):
    row = freeze_round(tmp_path)
    vote(tmp_path, row)
    marker = next((tmp_path / "assignments/T1/reports").glob("*.json")).with_suffix(".lock")
    marker.touch()
    vote(tmp_path, row)


def test_repeated_objection_moves_to_new_finding_id(tmp_path):
    for number, review in enumerate((
        BLOCK,
        b'{"verdict":"CHANGES","prior":[{"id":"R1","status":"not fixed"}],'
        b'"findings":[{"id":"R4","severity":"major","summary":"Repeats R1, not fixed: omission"}]}',
        b'{"verdict":"PASS","prior":[{"id":"R4","status":"fixed"}]}'
    ), start=1):
        row = freeze_round(tmp_path, number, mode="first")
        vote(tmp_path, row)
        vote(tmp_path, row, CODE, "second", review)
        result, _ = aggregate(tmp_path, row, [CODE])
        assert result.verdict == ("PASS" if number == 3 else "CHANGES")
        assert [finding.id for _, finding in result.blocking] == {1: ["R1"], 2: ["R4"], 3: []}[number]

