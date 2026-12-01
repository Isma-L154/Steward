from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

# Each batch is a Durable Object call with its own subrequests, but the calls themselves count
# against the Worker's. What does not fit waits for the next push, which continues from there.
MAX_BATCHES = 10


def next_batch(status: int, answer: Any) -> dict[str, Any] | None:
    """What is left of a push after a batch, or None when the push is over. An error ends it,
    and so does an answer without these fields: an object still on the previous version."""
    if status != HTTPStatus.OK or not isinstance(answer, dict):
        return None
    numbers, moves_left = answer.get("remaining"), answer.get("moves_left")
    if not isinstance(numbers, list) or type(moves_left) is not int or moves_left <= 0:
        return None
    if not numbers or any(type(number) is not int for number in numbers):
        return None
    return {"numbers": numbers, "moves_left": moves_left}


async def continue_batches(
    status: int, answer: Any, ask: Callable[[dict[str, Any]], Awaitable[tuple[int, Any]]]
) -> None:
    """Asks for the batches that follow the first one, one at a time."""
    batch = next_batch(status, answer)
    for _ in range(MAX_BATCHES):
        if batch is None:
            return
        following = next_batch(*await ask(batch))
        if following is not None and len(following["numbers"]) >= len(batch["numbers"]):
            return
        batch = following
