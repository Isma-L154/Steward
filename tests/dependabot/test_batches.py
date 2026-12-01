from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.batches import (
    MAX_BATCHES,
    SECONDS_TO_START_BATCHES,
    continue_batches,
    next_batch,
)


def _answer(visits_left: int, moves_left: int = 3) -> tuple[int, Any]:
    return 200, {"evaluated": 3, "visits_left": visits_left, "moves_left": moves_left}


def test_an_answer_with_visits_left_asks_for_another_batch() -> None:
    assert next_batch(*_answer(2, 1)) == {"visits_left": 2, "moves_left": 1}


def test_nothing_left_ends_the_push() -> None:
    assert next_batch(*_answer(0)) is None


def test_no_moves_left_ends_the_push() -> None:
    assert next_batch(*_answer(2, 0)) is None


def test_an_error_ends_the_push_whatever_its_body_says() -> None:
    assert next_batch(502, _answer(2)[1]) is None


def test_an_object_still_on_the_previous_version_ends_the_push() -> None:
    assert next_batch(200, {"evaluated": 3}) is None


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | st.text(max_size=3),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner),
    max_leaves=5,
)


@given(
    st.integers(100, 599),
    JSON | st.fixed_dictionaries({"visits_left": JSON, "moves_left": JSON}),
)
def test_any_other_answer_is_either_a_valid_batch_or_the_end(status: int, answer: Any) -> None:
    batch = next_batch(status, answer)
    if batch is not None:
        assert status == 200
        assert all(type(value) is int and value > 0 for value in batch.values())


async def _drive(
    answers: list[tuple[int, Any]], first: tuple[int, Any], seconds_per_batch: float = 0
) -> list[Any]:
    asked: list[Any] = []
    queue, now = iter(answers), [0.0]

    async def ask(batch: dict[str, int]) -> tuple[int, Any]:
        asked.append(batch)
        now[0] += seconds_per_batch
        return next(queue)

    await continue_batches(*first, ask, lambda: now[0])
    return asked


async def test_batches_follow_until_nothing_is_left() -> None:
    asked = await _drive([_answer(1, 2), _answer(0, 2)], _answer(3))
    assert asked == [
        {"visits_left": 3, "moves_left": 3},
        {"visits_left": 1, "moves_left": 2},
    ]


async def test_a_finished_push_asks_for_nothing() -> None:
    assert await _drive([], _answer(0)) == []


async def test_an_error_stops_the_batches() -> None:
    assert len(await _drive([(502, {"error": "github_error"})], _answer(2))) == 1


async def test_a_batch_that_makes_no_progress_is_the_last_one() -> None:
    assert len(await _drive([_answer(2)] * 5, _answer(2))) == 1


async def test_the_batches_of_one_delivery_are_bounded() -> None:
    answers = [_answer(199 - n) for n in range(150)]
    assert len(await _drive(answers, _answer(200))) == MAX_BATCHES == 10


async def test_no_batch_starts_too_late_to_finish() -> None:
    answers = [_answer(199 - n) for n in range(150)]
    asked = await _drive(answers, _answer(200), SECONDS_TO_START_BATCHES / 2)
    assert len(asked) == 2


async def test_a_delivery_already_late_starts_no_batch() -> None:
    asked: list[Any] = []

    async def ask(batch: dict[str, int]) -> tuple[int, Any]:
        asked.append(batch)
        return _answer(0)

    await continue_batches(*_answer(3), ask, lambda: SECONDS_TO_START_BATCHES)
    assert asked == []
