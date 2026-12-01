from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass

from steward.dependabot.decision import Decision, Kind
from steward.dependabot.ports import OpenUpdates, TurnMemory
from steward.github.models import RepoRef

# The most GitHub calls one evaluation can make; a test measures it.
MAX_CALLS_PER_UPDATE = 18
# Each move starts a CI run: moving every update after every merge would multiply them.
MAX_MOVES_PER_PUSH = 3
_MOVES = frozenset({Kind.MERGE, Kind.UPDATE_BRANCH})


@dataclass(frozen=True)
class Batch:
    """What one invocation could afford of a push, and what it leaves for the next one."""

    decisions: list[Decision]
    remaining: list[int]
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
        evaluate: Callable[[RepoRef, int], Awaitable[Decision]],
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
        numbers: Sequence[int] | None = None,
        moves_left: int = MAX_MOVES_PER_PUSH,
    ) -> Batch:
        """`numbers` are what an earlier batch of the same push left; without them, a new push."""
        if numbers is None:
            open_numbers = await self._github.open_dependabot_prs(repo)
            numbers = in_turn(open_numbers, await self._turns.last())
        remaining = list(numbers)
        decisions: list[Decision] = []
        # A runtime limit would cut an evaluation halfway: approved, say, but not merged.
        while remaining and moves_left > 0 and self._calls_left() >= MAX_CALLS_PER_UPDATE:
            number = remaining.pop(0)
            # Before evaluating, so an update that always fails cannot hold the turn.
            await self._turns.remember(number)
            decision = await self._evaluate(repo, number)
            decisions.append(decision)
            moves_left -= decision.kind in _MOVES
        return Batch(decisions, remaining if moves_left > 0 else [], moves_left)
