from dataclasses import replace

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.decision import (
    MAJOR_BROKEN,
    MAJOR_READY,
    MANAGED_LABELS,
    UPDATE_BLOCKED,
    UPDATE_BROKEN,
    Decision,
    Facts,
    Kind,
    decide,
)
from steward.dependabot.pushes import PushTrust
from steward.dependabot.update_type import UpdateType
from steward.dependabot.verdict import Verdict

MERGEABLE = Facts(
    authored_by_dependabot=True,
    pushes=PushTrust.TRUSTED,
    open=True,
    update_type=UpdateType.MINOR,
    verdict=Verdict.GREEN,
    has_required_checks=True,
    mergeable=True,
    behind_by=0,
    branch_update_requested=False,
    updated_by_steward=False,
)
CONFLICTING = replace(MERGEABLE, mergeable=False, updated_by_steward=True)
NOTHING = Decision(Kind.NOTHING)


def test_managed_labels() -> None:
    assert {"major-ready", "major-broken", "update-broken", "update-blocked"} == MANAGED_LABELS


@pytest.mark.parametrize("update_type", [UpdateType.PATCH, UpdateType.MINOR])
def test_green_up_to_date_minor_or_patch_merges(update_type: UpdateType) -> None:
    assert decide(replace(MERGEABLE, update_type=update_type)) == Decision(Kind.MERGE)


@pytest.mark.parametrize(
    "blocked",
    [replace(MERGEABLE, authored_by_dependabot=False), replace(MERGEABLE, open=False)],
)
def test_not_dependabot_or_not_open_does_nothing(blocked: Facts) -> None:
    assert decide(blocked) == NOTHING
    assert decide(replace(blocked, update_type=UpdateType.MAJOR)) == NOTHING


@pytest.mark.parametrize(
    ("verdict", "expected"),
    [
        (Verdict.GREEN, Decision(Kind.LABEL, MAJOR_READY)),
        (Verdict.RED, Decision(Kind.LABEL, MAJOR_BROKEN)),
        (Verdict.PENDING, NOTHING),
    ],
)
def test_major(verdict: Verdict, expected: Decision) -> None:
    assert decide(replace(MERGEABLE, update_type=UpdateType.MAJOR, verdict=verdict)) == expected


def test_red_minor_is_labelled_broken() -> None:
    assert decide(replace(MERGEABLE, verdict=Verdict.RED)) == Decision(Kind.LABEL, UPDATE_BROKEN)


def test_pending_minor_does_nothing_but_clear_stale_labels() -> None:
    cleared = Decision(Kind.NOTHING, clears_labels=True)
    assert decide(replace(MERGEABLE, verdict=Verdict.PENDING)) == cleared


@pytest.mark.parametrize(
    "facts",
    [
        replace(MERGEABLE, verdict=Verdict.PENDING, mergeable=None),
        replace(MERGEABLE, verdict=Verdict.PENDING, branch_update_requested=True, behind_by=1),
        replace(MERGEABLE, verdict=Verdict.PENDING, update_type=UpdateType.MAJOR),
        replace(MERGEABLE, verdict=Verdict.PENDING, pushes=PushTrust.UNKNOWN),
    ],
)
def test_labels_are_kept_while_something_may_still_block(facts: Facts) -> None:
    assert decide(facts).clears_labels is False


def test_no_required_checks_does_nothing() -> None:
    assert decide(replace(MERGEABLE, has_required_checks=False)) == NOTHING


@pytest.mark.parametrize("mergeable", [False, None])
def test_not_known_mergeable_does_nothing(mergeable: bool | None) -> None:
    assert decide(replace(MERGEABLE, mergeable=mergeable)) == NOTHING


@pytest.mark.parametrize("behind_by", [0, 2])
@pytest.mark.parametrize("has_required_checks", [True, False])
@pytest.mark.parametrize("verdict", [Verdict.GREEN, Verdict.PENDING])
@pytest.mark.parametrize("update_type", [UpdateType.PATCH, UpdateType.MINOR])
def test_a_conflict_on_a_branch_steward_updated_is_labelled_blocked(
    update_type: UpdateType, verdict: Verdict, has_required_checks: bool, behind_by: int
) -> None:
    facts = replace(
        CONFLICTING,
        update_type=update_type,
        verdict=verdict,
        has_required_checks=has_required_checks,
        behind_by=behind_by,
    )
    assert decide(facts) == Decision(Kind.LABEL, UPDATE_BLOCKED)


@pytest.mark.parametrize("verdict", [Verdict.GREEN, Verdict.PENDING])
def test_dependabot_rebases_a_conflict_on_a_branch_only_it_touched(verdict: Verdict) -> None:
    assert decide(replace(CONFLICTING, updated_by_steward=False, verdict=verdict)) == NOTHING


@pytest.mark.parametrize("verdict", [Verdict.GREEN, Verdict.PENDING])
def test_unknown_mergeability_is_not_a_conflict(verdict: Verdict) -> None:
    assert decide(replace(CONFLICTING, mergeable=None, verdict=verdict)) == NOTHING


def test_a_conflict_changes_no_other_decision() -> None:
    broken = Decision(Kind.LABEL, UPDATE_BROKEN)
    assert decide(replace(CONFLICTING, verdict=Verdict.RED)) == broken
    major = replace(CONFLICTING, update_type=UpdateType.MAJOR)
    assert decide(major) == Decision(Kind.LABEL, MAJOR_READY)
    assert decide(replace(major, verdict=Verdict.PENDING)) == NOTHING
    assert decide(replace(CONFLICTING, pushes=PushTrust.UNKNOWN)) == NOTHING
    assert decide(replace(CONFLICTING, open=False)) == NOTHING
    assert decide(replace(CONFLICTING, authored_by_dependabot=False)) == NOTHING


def test_behind_updates_the_branch() -> None:
    assert decide(replace(MERGEABLE, behind_by=2)) == Decision(Kind.UPDATE_BRANCH)


def test_behind_with_branch_update_already_requested_does_nothing() -> None:
    assert decide(replace(MERGEABLE, behind_by=2, branch_update_requested=True)) == NOTHING


@given(
    st.builds(
        Facts,
        authored_by_dependabot=st.booleans(),
        pushes=st.sampled_from(PushTrust),
        open=st.booleans(),
        update_type=st.sampled_from(UpdateType),
        verdict=st.sampled_from(Verdict),
        has_required_checks=st.booleans(),
        mergeable=st.none() | st.booleans(),
        behind_by=st.integers(min_value=0, max_value=50),
        branch_update_requested=st.booleans(),
        updated_by_steward=st.booleans(),
    )
)
def test_merge_only_for_green_dependabot_minor_or_patch_with_required_checks(
    facts: Facts,
) -> None:
    if decide(facts).kind is Kind.MERGE:
        assert facts.update_type is not UpdateType.MAJOR
        assert facts.verdict is Verdict.GREEN
        assert facts.authored_by_dependabot
        assert facts.pushes is PushTrust.TRUSTED
        assert facts.open
        assert facts.has_required_checks
        assert facts.mergeable is True
        assert facts.behind_by == 0


@given(
    st.builds(
        Facts,
        authored_by_dependabot=st.booleans(),
        pushes=st.sampled_from(PushTrust),
        open=st.booleans(),
        update_type=st.sampled_from(UpdateType),
        verdict=st.sampled_from(Verdict),
        has_required_checks=st.booleans(),
        mergeable=st.none() | st.booleans(),
        behind_by=st.integers(min_value=0, max_value=50),
        branch_update_requested=st.booleans(),
        updated_by_steward=st.booleans(),
    )
)
def test_labels_are_cleared_only_for_a_trusted_movable_update(facts: Facts) -> None:
    if decide(facts).clears_labels:
        assert decide(facts).kind is Kind.NOTHING
        assert facts.update_type is not UpdateType.MAJOR
        assert facts.pushes is PushTrust.TRUSTED
        assert facts.mergeable is True
        assert facts.verdict is Verdict.PENDING
        assert not facts.branch_update_requested


@pytest.mark.parametrize("update_type", list(UpdateType))
def test_a_push_by_someone_else_blocks_the_update(update_type: UpdateType) -> None:
    facts = replace(MERGEABLE, pushes=PushTrust.UNTRUSTED, update_type=update_type)
    assert decide(facts) == Decision(Kind.LABEL, UPDATE_BLOCKED)


@pytest.mark.parametrize("verdict", list(Verdict))
def test_pushes_not_known_yet_decide_nothing(verdict: Verdict) -> None:
    assert decide(replace(MERGEABLE, pushes=PushTrust.UNKNOWN, verdict=verdict)) == NOTHING
