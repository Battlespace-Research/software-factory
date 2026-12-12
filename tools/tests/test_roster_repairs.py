"""Changes to a review cannot silently drop an earlier commitment."""
import re

import pytest

from swfactory import assignments as a
from swfactory.roster import aggregate, begin_attempt
from test_profiles import peer, project
from test_roster import BLOCK, CODE, FIXED, PASS, freeze_round, vote


@pytest.mark.parametrize("role,artifact", [(CODE, "T1"), ("doc-reviewer-b", "plan")])
def test_retry_owes_named_blocker_until_explicitly_fixed(tmp_path, role, artifact):
    row = freeze_round(tmp_path, roles=(role,), mode="first", artifact=artifact)
    vote(tmp_path, row, role)
    vote(tmp_path, row, role, "second", BLOCK)
    assert aggregate(tmp_path, row, [role])[0].verdict == "CHANGES"
    begin_attempt(tmp_path, row, role, "second")  # interrupted dispatch
    vote(tmp_path, row, role, "second", b"unreadable")
    assert aggregate(tmp_path, row, [role])[0].verdict == "INCOMPLETE"
    vote(tmp_path, row, role, "second", PASS)
    result, _ = aggregate(tmp_path, row, [role])
    assert result.verdict == "CHANGES"
    assert [(name.split("--")[-1], f.id) for name, f in result.blocking] == [("second", "R1")]
    vote(tmp_path, row, role, "second", FIXED)
    assert aggregate(tmp_path, row, [role])[0].verdict == "PASS"


def test_interrupted_retry_preserves_named_blocker_across_rounds(tmp_path):
    row = freeze_round(tmp_path, mode=None)
    vote(tmp_path, row, data=BLOCK)
    begin_attempt(tmp_path, row, CODE, "primary")
    later = freeze_round(tmp_path, 2, mode=None)
    vote(tmp_path, later)
    assert aggregate(tmp_path, later, [CODE])[0].verdict == "CHANGES"
    vote(tmp_path, later, data=FIXED)
    assert aggregate(tmp_path, later, [CODE])[0].verdict == "PASS"


@pytest.mark.parametrize("flag", ["surface", "last_task", "start"])
def test_passing_categories_and_selection_inputs_cannot_disappear(tmp_path, flag):
    cfg = project(tmp_path)
    roles = [CODE, "lens-security"]
    rules = {flag: "a" * 40 if flag == "start" else True}
    old = a.freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, roles, rules=rules)
    for role in roles:
        vote(tmp_path, old, role)
    for changed, inputs in [([CODE], rules), (roles, None)]:
        with pytest.raises(ValueError, match="change roster T1 r2"):
            a.freeze(tmp_path, cfg, "T1", 2, "claude", None, "b" * 40, changed, rules=inputs)
    assert a.latest(tmp_path, "T1") == old


def test_authorized_new_scope_does_not_carry_previous_pass(tmp_path):
    from swfactory.roster import due

    second = "lens-security"
    cfg = project(tmp_path)
    old = a.freeze(tmp_path, cfg, "T1", 1, "openai", "openai", "a" * 40, [CODE, second])
    vote(tmp_path, old, CODE)
    vote(tmp_path, old, second, data=BLOCK)
    proposal = dict(old, round=2, rules={"surface": True})
    text = a.change_text(old, proposal)
    (tmp_path / "decisions.md").write_text(f"| D1 | now | owner: {text} | new scope | |")
    new = a.freeze(tmp_path, cfg, "T1", 2, "claude", None, "b" * 40, [CODE, second],
                   rules=proposal["rules"], decision="D1")
    assert new["change"]["new_rules"]["surface"]
    assert due(tmp_path, new)[1] == {}


def test_owner_authorizes_only_specified_artifact_round_and_change(tmp_path):
    old = a.freeze(tmp_path, project(tmp_path), "T1", 1, "openai", "openai", "a" * 40, [CODE])

    def update(name):
        config = project(tmp_path, profiles={"codex": {"reviewers": {CODE: [peer(name)]}}})
        return a.freeze(tmp_path, config, "T1", 2, "openai", None, "b" * 40, [CODE], decision="D2")

    def authorize(text):
        (tmp_path / "decisions.md").write_text(f"| D2 | today | owner: {text} | reason | |")

    authorize("change the test command")
    with pytest.raises(ValueError) as err:
        update("bob")
    phrase = re.search(r"change roster T1 r2 [0-9a-f]{64}", str(err.value))[0]
    for wrong in [phrase.replace("T1", "T2"), phrase.replace("r2", "r3")]:
        authorize(wrong)
        with pytest.raises(ValueError, match="change roster"):
            update("bob")
    authorize(phrase)
    with pytest.raises(ValueError, match="change roster"):
        update("alice")
    saved = update("bob")
    assert saved["change"]["old"] == old["roster"] and saved["change"]["new"] == saved["roster"]


def test_implementation_assignment_is_create_or_verify(tmp_path):
    cfg = project(tmp_path)
    first = a.implementation(tmp_path, cfg, "T1", {".": "a" * 40}, "openai", None, None)
    path = a.save_implementation(tmp_path, first)
    assert path == a.save_implementation(tmp_path, first)
    changed = a.implementation(tmp_path, cfg, "T1", {".": "b" * 40}, "openai", None, None)
    with pytest.raises(ValueError):
        a.save_implementation(tmp_path, changed)
    assert a.active_assignment(tmp_path, "T1") == first


def test_quick_logs_do_not_make_a_new_task_old(tmp_path):
    reviews = tmp_path / "reviews"
    reviews.mkdir()
    (reviews / "T1-quick-1.log").touch()
    current = reviews / "T1-custom.log"
    current.touch()
    cfg = project(tmp_path)
    assert a.recover_author(tmp_path, cfg, "T1", current_log=reviews / ".." / "reviews" / current.name) == (None, False)
    (reviews / "T1-r1-correctness.md").touch()
    assert a.recover_author(tmp_path, cfg, "T1", current_log=current) == (None, True)
