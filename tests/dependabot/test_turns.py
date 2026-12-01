from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.decision import MANAGED_LABELS
from steward.dependabot.turns import next_turns
from steward.github.models import OpenUpdate

TURNS = 3


def _update(number: int, base: str = "main", *labels: str) -> OpenUpdate:
    return OpenUpdate(number, base, frozenset(labels))


def _numbers(updates: list[OpenUpdate], base: str) -> list[int]:
    return [update.number for update in next_turns(updates, base, TURNS)]


def test_updates_into_the_pushed_branch_come_first() -> None:
    updates = [_update(9), _update(8, "development"), _update(7, "development")]
    assert _numbers(updates, "development") == [8, 7, 9]


def test_one_turn_is_kept_for_the_other_branches() -> None:
    updates = [_update(9), _update(8), _update(7), _update(3, "release/1.x")]
    assert _numbers(updates, "main") == [9, 8, 3]


def test_the_kept_turn_is_used_when_no_other_branch_has_updates() -> None:
    assert _numbers([_update(9), _update(8), _update(7), _update(3)], "main") == [9, 8, 7]


def test_updates_waiting_for_the_owner_go_last() -> None:
    updates = [_update(n, "main", "major-ready") for n in (9, 8, 7)] + [_update(3)]
    assert _numbers(updates, "main") == [3, 9, 8]


def test_waiting_updates_do_not_take_the_turn_of_a_branch_no_push_wakes() -> None:
    updates = [
        _update(9, "release/1.x"),
        *(_update(n, "main", "major-ready") for n in (8, 7, 3)),
    ]
    assert _numbers(updates, "main")[0] == 9


def test_other_labels_do_not_count_as_waiting() -> None:
    updates = [_update(9, "main", "dependencies", "major"), _update(8)]
    assert _numbers(updates, "main") == [9, 8]


def test_without_a_known_branch_githubs_order_is_kept() -> None:
    updates = [_update(9), _update(8, "development"), _update(3)]
    assert _numbers(updates, "") == [9, 8, 3]


_LABELS = st.frozensets(st.sampled_from([*sorted(MANAGED_LABELS), "dependencies"]), max_size=2)
_UPDATES = st.lists(
    st.builds(
        OpenUpdate,
        st.integers(1, 999),
        st.sampled_from(["main", "development", "release/1.x"]),
        _LABELS,
    ),
    unique_by=lambda update: update.number,
    max_size=12,
)
_BASE = st.sampled_from(["main", "development", "release/1.x", ""])


@given(_UPDATES, _BASE)
def test_every_turn_goes_to_a_different_open_update(updates: list[OpenUpdate], base: str) -> None:
    turns = next_turns(updates, base, TURNS)
    assert len(turns) == min(TURNS, len(updates)) == len({update.number for update in turns})
    assert set(turns) <= set(updates)


@given(_UPDATES, _BASE)
def test_a_waiting_update_never_takes_the_turn_of_one_that_can_move(
    updates: list[OpenUpdate], base: str
) -> None:
    turns = next_turns(updates, base, TURNS)
    if any(update.labels & MANAGED_LABELS for update in turns):
        movable = {update for update in updates if not update.labels & MANAGED_LABELS}
        assert movable <= set(turns)


@given(_UPDATES, _BASE)
def test_an_update_into_another_branch_always_gets_a_turn(
    updates: list[OpenUpdate], base: str
) -> None:
    movable = [update for update in updates if not update.labels & MANAGED_LABELS]
    if any(update.base_ref != base for update in movable):
        assert any(update.base_ref != base for update in next_turns(updates, base, TURNS))


@given(_UPDATES, _BASE)
def test_the_pushed_branch_gets_every_turn_the_others_do_not_need(
    updates: list[OpenUpdate], base: str
) -> None:
    movable = [update for update in updates if not update.labels & MANAGED_LABELS]
    own = [update for update in movable if update.base_ref == base]
    turns = [update for update in next_turns(updates, base, TURNS) if update in own]
    assert len(turns) >= min(len(own), TURNS - 1)
