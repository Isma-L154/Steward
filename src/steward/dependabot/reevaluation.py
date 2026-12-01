from collections.abc import Awaitable, Callable, Sequence

from steward.dependabot.decision import Decision
from steward.dependabot.ports import OpenUpdates, TurnMemory
from steward.github.models import RepoRef

_MAX_OPEN_PER_PUSH = 3
# The most GitHub calls one evaluation can make; a test measures it.
MAX_CALLS_PER_UPDATE = 19


def in_turn(numbers: Sequence[int], last: int | None) -> list[int]:
    """Newest first, starting after the update that had the last turn and wrapping around."""
    newest_first = sorted(numbers, reverse=True)
    if last is None:
        return newest_first
    return [n for n in newest_first if n < last] + [n for n in newest_first if n >= last]


class Reevaluation:
    """After a base branch moves, open updates may be behind it with no CI run left to wake
    them. A push cannot afford them all, so they take turns: whatever state the others are in,
    each one is reached a few pushes later at most."""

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

    async def run(self, repo: RepoRef) -> list[Decision]:
        numbers = await self._github.open_dependabot_prs(repo)
        decisions: list[Decision] = []
        for number in in_turn(numbers, await self._turns.last())[:_MAX_OPEN_PER_PUSH]:
            # A runtime limit would cut the evaluation halfway: approved, say, but not merged.
            if self._calls_left() < MAX_CALLS_PER_UPDATE:
                break
            # Before evaluating, so an update that always fails cannot hold the turn.
            await self._turns.remember(number)
            decisions.append(await self._evaluate(repo, number))
        return decisions
