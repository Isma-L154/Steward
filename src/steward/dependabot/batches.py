from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Any

# Each batch is a Durable Object call with its own subrequests, but the calls themselves count
# against the Worker's. What does not fit waits for the next push, which continues from there.
MAX_BATCHES = 10
# GitHub gives up on a delivery after 10 seconds and the runtime then allows 30 more. A batch
# cut by that limit could leave an update approved but not merged.
SECONDS_TO_START_BATCHES = 15.0


def next_batch(status: int, answer: Any) -> dict[str, int] | None:
    """What is left of a push after a batch, or None when the push is over. An error ends it,
    and so does an answer without these fields: an object still on the previous version."""
    if status != HTTPStatus.OK or not isinstance(answer, dict):
        return None
    visits_left, moves_left = answer.get("visits_left"), answer.get("moves_left")
    if type(visits_left) is not int or type(moves_left) is not int:
        return None
    if visits_left <= 0 or moves_left <= 0:
        return None
    return {"visits_left": visits_left, "moves_left": moves_left}


async def continue_batches(
    status: int,
    answer: Any,
    ask: Callable[[dict[str, int]], Awaitable[tuple[int, Any]]],
    elapsed: Callable[[], float],
) -> None:
    """Asks for the batches that follow the first one, one at a time. `elapsed` is the seconds
    since the delivery started."""
    batch = next_batch(status, answer)
    for _ in range(MAX_BATCHES):
        if batch is None or elapsed() >= SECONDS_TO_START_BATCHES:
            return
        following = next_batch(*await ask(batch))
        if following is not None and following["visits_left"] >= batch["visits_left"]:
            return
        batch = following
