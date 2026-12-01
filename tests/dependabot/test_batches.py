from typing import Any

from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.batches import MAX_BATCHES, continue_batches, next_batch


def test_an_answer_with_updates_left_asks_for_another_batch() -> None:
    answer = {"evaluated": 3, "remaining": [4, 2], "moves_left": 1}
    assert next_batch(200, answer) == {"numbers": [4, 2], "moves_left": 1}


def test_nothing_left_ends_the_push() -> None:
    assert next_batch(200, {"evaluated": 3, "remaining": [], "moves_left": 3}) is None


def test_no_moves_left_ends_the_push() -> None:
    assert next_batch(200, {"evaluated": 3, "remaining": [4], "moves_left": 0}) is None


def test_an_error_ends_the_push() -> None:
    assert next_batch(502, {"error": "github_error"}) is None


def test_an_error_ends_the_push_whatever_its_body_says() -> None:
    assert next_batch(502, {"remaining": [4], "moves_left": 3}) is None


def test_an_object_still_on_the_previous_version_ends_the_push() -> None:
    assert next_batch(200, {"evaluated": 3}) is None


JSON = st.recursive(
    st.none() | st.booleans() | st.integers() | st.text(max_size=3),
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(st.text(max_size=3), inner),
    max_leaves=5,
)


@given(st.integers(100, 599), JSON | st.fixed_dictionaries({"remaining": JSON, "moves_left": JSON}))
def test_any_other_answer_is_either_a_valid_batch_or_the_end(status: int, answer: Any) -> None:
    batch = next_batch(status, answer)
    if batch is not None:
        assert status == 200
        assert batch["numbers"]
        assert all(type(number) is int for number in batch["numbers"])
        assert type(batch["moves_left"]) is int
        assert batch["moves_left"] > 0


async def _drive(answers: list[tuple[int, Any]], first: tuple[int, Any]) -> list[Any]:
    asked: list[Any] = []
    queue = iter(answers)

    async def ask(batch: dict[str, Any]) -> tuple[int, Any]:
        asked.append(batch)
        return next(queue)

    await continue_batches(*first, ask)
    return asked


def _answer(remaining: list[int], moves_left: int = 3) -> tuple[int, Any]:
    return 200, {"remaining": remaining, "moves_left": moves_left}


async def test_batches_follow_until_nothing_is_left() -> None:
    asked = await _drive([_answer([2], 2), _answer([])], _answer([4, 3, 2]))
    assert asked == [{"numbers": [4, 3, 2], "moves_left": 3}, {"numbers": [2], "moves_left": 2}]


async def test_a_finished_push_asks_for_nothing() -> None:
    assert await _drive([], _answer([])) == []


async def test_an_error_stops_the_batches() -> None:
    assert len(await _drive([(502, {"error": "github_error"})], _answer([4, 3]))) == 1


async def test_a_batch_that_makes_no_progress_is_the_last_one() -> None:
    assert len(await _drive([_answer([4, 3])] * 5, _answer([4, 3]))) == 1


async def test_the_batches_of_one_delivery_are_bounded() -> None:
    many = list(range(1, 200))
    answers = [_answer(many[n + 1 :]) for n in range(150)]
    assert len(await _drive(answers, _answer(many))) == MAX_BATCHES
