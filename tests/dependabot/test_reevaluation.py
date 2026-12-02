from collections.abc import Awaitable, Callable

from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.reevaluation import (
    MAX_EVALUATIONS_PER_PUSH,
    MAX_MOVES_PER_PUSH,
    Reevaluation,
    Turn,
    setup_retry_delay_ms,
    start_turn,
)
from steward.github.http import GitHubError
from steward.github.models import RepoRef
from tests.dependabot.fakes import REPO, FakeGitHub, FakeTurns

NUMBERS = st.lists(st.integers(1, 40), unique=True, max_size=30)


def _evaluator(
    read: list[int], moves: frozenset[int] = frozenset(), fails: frozenset[int] = frozenset()
) -> Callable[[RepoRef, int], Awaitable[bool]]:
    async def attempt(repo: RepoRef, number: int) -> bool:
        read.append(number)
        if number in fails:
            raise GitHubError(502, f"/pulls/{number}")
        return number in moves

    return attempt


def _reevaluation(
    open_numbers: list[int],
    attempt: Callable[[RepoRef, int], Awaitable[bool]],
    turns: FakeTurns | None = None,
) -> Reevaluation:
    return Reevaluation(FakeGitHub(open_numbers=open_numbers), attempt, turns or FakeTurns())


async def _push(reevaluation: Reevaluation) -> None:
    more = await reevaluation.step(REPO, pushed=True)
    while more:
        more = await reevaluation.step(REPO, pushed=False)


async def test_one_step_evaluates_one_update() -> None:
    read: list[int] = []
    assert await _reevaluation([3, 2, 1], _evaluator(read)).step(REPO, pushed=True) is True
    assert read == [3]


async def test_the_last_update_of_a_turn_ends_it() -> None:
    assert await _reevaluation([3], _evaluator([])).step(REPO, pushed=True) is False


async def test_a_push_goes_past_every_update_that_cannot_move() -> None:
    read: list[int] = []
    await _push(_reevaluation([9, 8, 7, 1], _evaluator(read)))
    assert read == [9, 8, 7, 1]


async def test_a_push_starts_at_most_two_moves_and_the_rest_opens_the_next_turn() -> None:
    read: list[int] = []
    reevaluation = _reevaluation([4, 3, 2, 1], _evaluator(read, moves=frozenset({1, 2, 3, 4})))
    await _push(reevaluation)
    assert read == [4, 3]
    await _push(reevaluation)
    assert read == [4, 3, 2, 1]


async def test_an_update_that_did_not_move_is_not_a_move() -> None:
    read: list[int] = []
    await _push(_reevaluation([5, 4, 3, 2, 1], _evaluator(read, moves=frozenset({4, 2}))))
    assert read == [5, 4, 3, 2]


async def test_a_push_makes_at_most_ten_evaluations() -> None:
    read: list[int] = []
    reevaluation = _reevaluation(list(range(25, 0, -1)), _evaluator(read))
    for _ in range(3):
        await _push(reevaluation)
    assert read == [*range(25, 0, -1), 25, 24, 23, 22, 21]


async def test_no_open_updates_evaluates_nothing() -> None:
    read: list[int] = []
    assert await _reevaluation([], _evaluator(read)).step(REPO, pushed=True) is False
    assert read == []


async def test_without_a_push_or_a_turn_nothing_is_read() -> None:
    github = FakeGitHub(open_numbers=[1])
    read: list[int] = []
    reevaluation = Reevaluation(github, _evaluator(read), FakeTurns())
    assert await reevaluation.step(REPO, pushed=False) is False
    assert read == []


async def test_a_push_that_finds_nothing_open_forgets_who_was_waiting() -> None:
    read: list[int] = []
    turns = FakeTurns(Turn((2, 1), 5, 2))
    assert await _reevaluation([], _evaluator(read), turns).step(REPO, pushed=True) is False
    assert await _reevaluation([], _evaluator(read), turns).step(REPO, pushed=False) is False
    assert read == []


async def test_a_push_is_handled_once_its_turn_is_stored() -> None:
    turns, events = FakeTurns(), list[tuple[str, object]]()

    async def started() -> None:
        events.append(("started", turns.turn.remaining))

    async def attempt(repo: RepoRef, number: int) -> bool:
        events.append(("attempt", number))
        return False

    reevaluation = _reevaluation([2, 1], attempt, turns)
    await reevaluation.step(REPO, pushed=True, started=started)
    await reevaluation.step(REPO, pushed=False, started=started)
    assert events == [("started", (2, 1)), ("attempt", 2), ("attempt", 1)]


async def test_a_failed_call_goes_on_with_the_next_update() -> None:
    read: list[int] = []
    await _push(_reevaluation([3, 2, 1], _evaluator(read, fails=frozenset({3, 2}))))
    assert read == [3, 2, 1]


async def test_an_update_is_off_the_turn_before_it_is_evaluated() -> None:
    turns = FakeTurns()
    seen: list[Turn] = []

    async def attempt(repo: RepoRef, number: int) -> bool:
        seen.append(turns.turn)
        return False

    await _reevaluation([2, 1], attempt, turns).step(REPO, pushed=True)
    assert seen == [Turn((1,), MAX_EVALUATIONS_PER_PUSH - 1, MAX_MOVES_PER_PUSH)]


async def test_a_move_is_paid_from_the_turn() -> None:
    turns = FakeTurns()
    read: list[int] = []
    reevaluation = _reevaluation([2, 1], _evaluator(read, moves=frozenset({2})), turns)
    await reevaluation.step(REPO, pushed=True)
    assert turns.turn.moves == MAX_MOVES_PER_PUSH - 1


async def test_any_error_in_one_update_goes_on_with_the_next() -> None:
    read: list[int] = []

    async def attempt(repo: RepoRef, number: int) -> bool:
        read.append(number)
        if number == 3:
            raise KeyError("head")
        return False

    await _push(_reevaluation([3, 2, 1], attempt))
    assert read == [3, 2, 1]


def test_a_failed_start_is_retried_three_times_then_dropped() -> None:
    assert [setup_retry_delay_ms(attempt) for attempt in range(5)] == [
        30_000,
        120_000,
        480_000,
        None,
        None,
    ]


class Killed(BaseException):
    """The runtime ending the isolate: nothing in Steward can catch it."""


async def test_a_crash_moves_on_instead_of_repeating_the_update() -> None:
    turns, read = FakeTurns(), []

    async def crash(repo: RepoRef, number: int) -> bool:
        read.append(number)
        raise Killed

    reevaluation = _reevaluation([2, 1], crash, turns)
    for pushed in (True, False):
        try:
            await reevaluation.step(REPO, pushed=pushed)
        except Killed:
            continue
    assert read == [2, 1]


async def test_a_push_in_the_middle_of_a_turn_keeps_who_was_waiting_first() -> None:
    read: list[int] = []
    reevaluation = _reevaluation([4, 3, 2, 1], _evaluator(read))
    await reevaluation.step(REPO, pushed=True)
    await _push(reevaluation)
    assert read == [4, 3, 2, 1, 4]


async def test_an_update_into_any_base_gets_a_turn_under_endless_pushes_that_move() -> None:
    read: list[int] = []
    moves = frozenset({9, 8, 7, 6})
    reevaluation = _reevaluation([9, 8, 7, 6, 1], _evaluator(read, moves=moves))
    for _ in range(3):
        await _push(reevaluation)
    assert 1 in read


@given(NUMBERS, NUMBERS)
def test_a_turn_is_exactly_the_open_updates(left: list[int], open_numbers: list[int]) -> None:
    turn = start_turn(tuple(left), open_numbers)
    assert sorted(turn.remaining) == sorted(open_numbers)
    assert (turn.evaluations, turn.moves) == (MAX_EVALUATIONS_PER_PUSH, MAX_MOVES_PER_PUSH)


@given(NUMBERS, NUMBERS)
def test_who_was_waiting_goes_first_in_the_same_order(
    left: list[int], open_numbers: list[int]
) -> None:
    waiting = [number for number in left if number in open_numbers]
    remaining = start_turn(tuple(left), open_numbers).remaining
    assert list(remaining[: len(waiting)]) == waiting
    newcomers = [number for number in open_numbers if number not in left]
    assert list(remaining[len(waiting) :]) == newcomers


@given(
    st.lists(st.integers(1, 40), unique=True, min_size=1, max_size=30),
    st.sets(st.integers(1, 40)),
)
async def test_every_open_update_is_evaluated_within_enough_pushes(
    open_numbers: list[int], moves: set[int]
) -> None:
    read: list[int] = []
    reevaluation = _reevaluation(open_numbers, _evaluator(read, moves=frozenset(moves)))
    for _ in range(len(open_numbers)):
        before = len(read)
        await _push(reevaluation)
        assert len(read) - before <= MAX_EVALUATIONS_PER_PUSH
        assert sum(number in moves for number in read[before:]) <= MAX_MOVES_PER_PUSH
    assert set(read) == set(open_numbers)
