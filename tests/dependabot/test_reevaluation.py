from collections.abc import Awaitable, Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.decision import Decision, Kind
from steward.dependabot.reevaluation import MAX_CALLS_PER_UPDATE, Reevaluation, in_turn
from steward.github.http import GitHubError
from steward.github.models import RepoRef
from tests.dependabot.fakes import REPO, FakeGitHub, FakeTurns

PLENTY = 10 * MAX_CALLS_PER_UPDATE


def _evaluator(
    read: list[int], failing: frozenset[int] = frozenset()
) -> Callable[[RepoRef, int], Awaitable[Decision]]:
    async def evaluate(repo: RepoRef, number: int) -> Decision:
        read.append(number)
        if number in failing:
            raise GitHubError(502, f"/pulls/{number}")
        return Decision(Kind.NOTHING)

    return evaluate


async def _push(
    open_numbers: list[int],
    turns: FakeTurns,
    calls_left: Callable[[], int] = lambda: PLENTY,
    failing: frozenset[int] = frozenset(),
) -> list[int]:
    read: list[int] = []
    reevaluation = Reevaluation(
        FakeGitHub(open_numbers=open_numbers), _evaluator(read, failing), turns, calls_left
    )
    await reevaluation.run(REPO)
    return read


async def test_the_first_push_takes_the_newest_updates() -> None:
    assert await _push([3, 9, 7, 8], FakeTurns()) == [9, 8, 7]


async def test_the_next_push_continues_where_the_last_one_stopped() -> None:
    turns = FakeTurns()
    await _push([9, 8, 7, 3], turns)
    assert await _push([9, 8, 7, 3], turns) == [3, 9, 8]


async def test_three_updates_that_never_move_do_not_hide_an_older_one() -> None:
    turns = FakeTurns()
    first, second = await _push([9, 8, 7, 3], turns), await _push([9, 8, 7, 3], turns)
    assert 3 in first + second


async def test_up_to_three_open_updates_are_all_taken_on_every_push() -> None:
    turns = FakeTurns()
    for _ in range(4):
        assert sorted(await _push([9, 5, 3], turns)) == [3, 5, 9]


async def test_an_update_that_closed_does_not_break_the_rotation() -> None:
    assert await _push([9, 8, 3], FakeTurns(7)) == [3, 9, 8]


async def test_no_open_updates_takes_no_turn() -> None:
    turns = FakeTurns(7)
    assert await _push([], turns) == []
    assert turns.number == 7


async def test_an_error_ends_the_push_and_the_next_one_goes_past_it() -> None:
    turns = FakeTurns()
    with pytest.raises(GitHubError):
        await _push([9, 8, 7], turns, failing=frozenset({9}))
    assert (await _push([9, 8, 7], turns))[0] == 8


async def test_an_update_that_could_not_finish_is_not_started() -> None:
    left = iter([MAX_CALLS_PER_UPDATE, MAX_CALLS_PER_UPDATE - 1])
    turns = FakeTurns()
    assert await _push([9, 8, 7], turns, lambda: next(left)) == [9]
    assert await _push([9, 8, 7], turns) == [8, 7, 9]


NUMBERS = st.lists(st.integers(1, 500), unique=True, max_size=15)


@given(NUMBERS, st.none() | st.integers(1, 500))
def test_every_open_update_appears_once_in_the_order(numbers: list[int], last: int | None) -> None:
    assert sorted(in_turn(numbers, last)) == sorted(numbers)


@given(NUMBERS, st.none() | st.integers(1, 500), st.integers(1, 3))
async def test_every_open_update_gets_a_turn_whatever_the_others_do(
    numbers: list[int], last: int | None, per_push: int
) -> None:
    turns, seen = FakeTurns(last), set[int]()
    pushes = -(-len(numbers) // per_push)
    for _ in range(pushes):
        left = iter([PLENTY] * per_push + [0])
        seen |= set(await _push(numbers, turns, lambda left=left: next(left)))  # type: ignore[misc]
    assert seen == set(numbers)


@given(NUMBERS.filter(bool), st.integers(1, 3))
async def test_new_updates_never_starve_the_ones_already_open(
    numbers: list[int], arrivals: int
) -> None:
    turns, seen, open_numbers = FakeTurns(max(numbers)), set[int](), list(numbers)
    for _ in range(len(numbers) + 1):
        seen |= set(await _push(open_numbers, turns))
        open_numbers += [max(open_numbers) + 1 + n for n in range(arrivals)]
    assert set(numbers) <= seen
