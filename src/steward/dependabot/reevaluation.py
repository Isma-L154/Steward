from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from steward.dependabot.decision import Attempt
from steward.dependabot.ports import OpenUpdates, TurnMemory
from steward.github.models import RepoRef

# The most GitHub calls one evaluation can make; a test measures it.
MAX_CALLS_PER_UPDATE = 18
# Each move starts a CI run: moving every update after every merge would multiply them.
MAX_MOVES_PER_PUSH = 3


@dataclass(frozen=True)
class Batch:
    """What one invocation could afford of a push, and what it leaves for the next one."""

    attempts: list[Attempt]
    visits_left: int
    moves_left: int


def in_turn(numbers: Sequence[int], last: int | None) -> list[int]:
    """Newest first, starting after the update that had the last turn and wrapping around."""
    newest_first = sorted(numbers, reverse=True)
    if last is None:
        return newest_first
    return [n for n in newest_first if n < last] + [n for n in newest_first if n >= last]


class Reevaluation:
    """After a base branch moves, open updates may be behind it with no CI run left to wake
    them. A push goes through them until a few have moved, starting where the last push stopped,
    so the ones that cannot move hide nobody."""

    def __init__(
        self,
        github: OpenUpdates,
        evaluate: Callable[[RepoRef, int], Awaitable[Attempt]],
        turns: TurnMemory,
        calls_left: Callable[[], int],
    ) -> None:
        self._github = github
        self._evaluate = evaluate
        self._turns = turns
        self._calls_left = calls_left

    async def run(
        self,
        repo: RepoRef,
        visits_left: int | None = None,
        moves_left: int = MAX_MOVES_PER_PUSH,
    ) -> Batch:
        """`visits_left` is what an earlier batch of the same push left; without it, a new push.
        Batches go on from the stored turn, not from a list of their own, so pushes that overlap
        share the work instead of repeating it."""
        open_numbers = await self._github.open_dependabot_prs(repo)
        pending = in_turn(open_numbers, await self._turns.last())[:visits_left]
        attempts: list[Attempt] = []
        # A runtime limit would cut an evaluation halfway: approved, say, but not merged.
        while pending and moves_left > 0 and self._calls_left() >= MAX_CALLS_PER_UPDATE:
            number = pending.pop(0)
            # Before evaluating, so an update that always fails cannot hold the turn.
            await self._turns.remember(number)
            attempt = await self._evaluate(repo, number)
            attempts.append(attempt)
            moves_left -= attempt.moved
        return Batch(attempts, len(pending) if moves_left > 0 else 0, moves_left)
