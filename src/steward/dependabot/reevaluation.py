from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from steward.dependabot.ports import DependabotGitHub
from steward.github.http import GitHubError
from steward.github.models import RepoRef

# Each move starts a CI run, and each evaluation costs about ten of the calls GitHub allows per
# hour: without both limits, every merge would move every open update again.
MAX_MOVES_PER_PUSH = 2
MAX_EVALUATIONS_PER_PUSH = 10


@dataclass(frozen=True)
class Turn:
    """The open updates still to evaluate, and what the last push may still spend on them."""

    remaining: tuple[int, ...]
    evaluations: int
    moves: int

    @property
    def goes_on(self) -> bool:
        return bool(self.remaining) and self.evaluations > 0 and self.moves > 0


EMPTY_TURN = Turn((), 0, 0)


def start_turn(left: Sequence[int], open_numbers: Sequence[int]) -> Turn:
    """Whoever was left waiting goes first, so no update can keep another from its turn."""
    waiting = [number for number in left if number in open_numbers]
    newcomers = [number for number in open_numbers if number not in waiting]
    return Turn((*waiting, *newcomers), MAX_EVALUATIONS_PER_PUSH, MAX_MOVES_PER_PUSH)


class Turns(Protocol):
    async def load(self) -> Turn: ...
    async def save(self, turn: Turn) -> None: ...


class Reevaluation:
    """After a base branch moves, open updates may be behind it with no CI run left to wake them."""

    def __init__(
        self,
        github: DependabotGitHub,
        attempt: Callable[[RepoRef, int], Awaitable[bool]],
        turns: Turns,
    ) -> None:
        self._github = github
        self._attempt = attempt
        self._turns = turns

    async def step(self, repo: RepoRef, pushed: bool) -> bool:
        """Evaluates one update and tells whether the turn goes on."""
        turn = await self._turns.load()
        if pushed:
            turn = start_turn(turn.remaining, await self._github.open_dependabot_prs(repo))
        if not turn.goes_on:
            await self._turns.save(turn)
            return False
        number, *rest = turn.remaining
        turn = replace(turn, remaining=tuple(rest), evaluations=turn.evaluations - 1)
        # Before evaluating: the runtime repeats an alarm that crashes, and it must move on.
        await self._turns.save(turn)
        try:
            moved = await self._attempt(repo, number)
        except GitHubError as error:
            print(f"{repo.full_name}#{number}: {error}")
            moved = False
        if moved:
            turn = replace(turn, moves=turn.moves - 1)
            await self._turns.save(turn)
        return turn.goes_on
