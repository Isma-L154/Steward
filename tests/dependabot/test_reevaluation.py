from collections.abc import Awaitable, Callable, Iterator

import pytest
from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.decision import Attempt, Decision, Kind
from steward.dependabot.reevaluation import (
    MAX_CALLS_PER_UPDATE,
    MAX_MOVES_PER_PUSH,
    Batch,
    Reevaluation,
    in_turn,
)
from steward.github.http import GitHubError
from steward.github.models import RepoRef
from tests.dependabot.fakes import REPO, FakeGitHub, FakeTurns

PLENTY = 10 * MAX_CALLS_PER_UPDATE
NOTHING = Attempt(Decision(Kind.NOTHING), moved=False)
MOVED = Attempt(Decision(Kind.UPDATE_BRANCH), moved=True)
REFUSED = Attempt(Decision(Kind.MERGE), moved=False)


def _evaluator(
    read: list[int],
    movable: frozenset[int] = frozenset(),
    failing: frozenset[int] = frozenset(),
    answer: Attempt = MOVED,
) -> Callable[[RepoRef, int], Awaitable[Attempt]]:
    async def evaluate(repo: RepoRef, number: int) -> Attempt:
        read.append(number)
        if number in failing:
            raise GitHubError(502, f"/pulls/{number}")
        return answer if number in movable else NOTHING

    return evaluate


def _reevaluation(
    open_numbers: list[int],
    evaluate: Callable[[RepoRef, int], Awaitable[Attempt]],
    turns: FakeTurns | None = None,
    per_batch: int = 99,
) -> Reevaluation:
    """Each batch can afford `per_batch` updates."""

    def budget() -> Iterator[int]:
        while True:
            yield from [PLENTY] * per_batch
            yield 0

    left = budget()
    return Reevaluation(
        FakeGitHub(open_numbers=open_numbers), evaluate, turns or FakeTurns(), lambda: next(left)
    )


async def test_a_push_goes_past_every_update_that_cannot_move() -> None:
    read: list[int] = []
    batch = await _reevaluation([9, 8, 7, 6, 3], _evaluator(read, frozenset({3}))).run(REPO)
    assert read == [9, 8, 7, 6, 3]
    assert batch == Batch([NOTHING] * 4 + [MOVED], 0, 2)


async def test_a_push_moves_at_most_three_updates() -> None:
    read: list[int] = []
    numbers = [9, 8, 7, 6, 5]
    batch = await _reevaluation(numbers, _evaluator(read, frozenset(numbers))).run(REPO)
    assert read == [9, 8, 7]
    assert batch == Batch([MOVED] * MAX_MOVES_PER_PUSH, 0, 0)


async def test_what_github_refuses_is_not_a_move() -> None:
    read: list[int] = []
    numbers = [9, 8, 7, 6]
    evaluate = _evaluator(read, frozenset(numbers), answer=REFUSED)
    assert (await _reevaluation(numbers, evaluate).run(REPO)).moves_left == MAX_MOVES_PER_PUSH
    assert read == numbers


async def test_the_first_push_starts_with_the_newest() -> None:
    read: list[int] = []
    await _reevaluation([3, 9, 7, 8], _evaluator(read)).run(REPO)
    assert read == [9, 8, 7, 3]


async def test_the_next_push_continues_where_the_last_one_stopped() -> None:
    read: list[int] = []
    numbers, turns = [9, 8, 7, 6, 5], FakeTurns()
    await _reevaluation(numbers, _evaluator(read, frozenset(numbers)), turns).run(REPO)
    await _reevaluation(numbers, _evaluator(read, frozenset(numbers)), turns).run(REPO)
    assert read == [9, 8, 7, 6, 5, 9]


async def test_what_does_not_fit_is_left_for_another_batch() -> None:
    read: list[int] = []
    reevaluation = _reevaluation([9, 8, 7, 3], _evaluator(read, frozenset({8})), per_batch=3)
    batch = await reevaluation.run(REPO)
    assert (read, batch.visits_left, batch.moves_left) == ([9, 8, 7], 1, 2)


async def test_a_later_batch_visits_no_more_than_what_was_left() -> None:
    read: list[int] = []
    reevaluation = _reevaluation([9, 8, 7, 3], _evaluator(read), FakeTurns(8))
    assert await reevaluation.run(REPO, 2, 1) == Batch([NOTHING] * 2, 0, 1)
    assert read == [7, 3]


async def test_updates_closed_between_batches_end_the_push() -> None:
    assert (await _reevaluation([], _evaluator([])).run(REPO, 4, 2)).visits_left == 0


async def test_no_moves_left_evaluates_nothing() -> None:
    read: list[int] = []
    assert await _reevaluation([9], _evaluator(read)).run(REPO, 1, 0) == Batch([], 0, 0)
    assert read == []


async def test_overlapping_pushes_share_the_rotation_instead_of_repeating_it() -> None:
    read: list[int] = []
    numbers, turns = [9, 8, 7, 6, 5, 4], FakeTurns()
    evaluate = _evaluator(read)
    first = await _reevaluation(numbers, evaluate, turns, per_batch=2).run(REPO)
    await _reevaluation(numbers, evaluate, turns, per_batch=2).run(REPO)
    await _reevaluation(numbers, evaluate, turns, per_batch=2).run(
        REPO, first.visits_left, first.moves_left
    )
    assert read == numbers


async def test_an_update_that_closed_does_not_break_the_rotation() -> None:
    read: list[int] = []
    await _reevaluation([9, 8, 3], _evaluator(read), FakeTurns(7)).run(REPO)
    assert read == [3, 9, 8]


async def test_no_open_updates_takes_no_turn() -> None:
    turns = FakeTurns(7)
    assert await _reevaluation([], _evaluator([]), turns).run(REPO) == Batch(
        [], 0, MAX_MOVES_PER_PUSH
    )
    assert turns.number == 7


async def test_an_error_ends_the_push_and_the_next_one_goes_past_it() -> None:
    turns, read = FakeTurns(), list[int]()
    with pytest.raises(GitHubError):
        await _reevaluation([9, 8, 7], _evaluator(read, failing=frozenset({9})), turns).run(REPO)
    assert read == [9]
    await _reevaluation([9, 8, 7], _evaluator(read), turns).run(REPO)
    assert read == [9, 8, 7, 9]


NUMBERS = st.lists(st.integers(1, 500), unique=True, max_size=15)
LAST = st.none() | st.integers(1, 500)


@given(NUMBERS, LAST)
def test_every_open_update_appears_once_in_the_order(numbers: list[int], last: int | None) -> None:
    assert sorted(in_turn(numbers, last)) == sorted(numbers)


async def _whole_push(
    numbers: list[int], movable: frozenset[int], turns: FakeTurns, per_batch: int
) -> tuple[list[int], int]:
    read: list[int] = []
    reevaluation = _reevaluation(numbers, _evaluator(read, movable), turns, per_batch)
    batch = await reevaluation.run(REPO)
    while batch.visits_left:
        before = batch.visits_left
        batch = await reevaluation.run(REPO, batch.visits_left, batch.moves_left)
        assert batch.visits_left < before
    return read, MAX_MOVES_PER_PUSH - batch.moves_left


@given(NUMBERS, st.data(), LAST, st.integers(1, 4))
async def test_one_push_reaches_every_update_unless_three_others_moved(
    numbers: list[int], data: st.DataObject, last: int | None, per_batch: int
) -> None:
    movable = frozenset(data.draw(st.sets(st.sampled_from(numbers)) if numbers else st.just(set())))
    read, moves = await _whole_push(numbers, movable, FakeTurns(last), per_batch)
    assert len(read) == len(set(read))
    assert moves == min(len(movable), MAX_MOVES_PER_PUSH)
    assert set(read) == set(numbers) or moves == MAX_MOVES_PER_PUSH


@given(NUMBERS, LAST, st.integers(1, 4))
async def test_every_update_gets_a_turn_even_if_all_the_others_keep_moving(
    numbers: list[int], last: int | None, per_batch: int
) -> None:
    turns, seen = FakeTurns(last), set[int]()
    for _ in range(-(-len(numbers) // MAX_MOVES_PER_PUSH)):
        read, _ = await _whole_push(numbers, frozenset(numbers), turns, per_batch)
        seen |= set(read)
    assert seen == set(numbers)
