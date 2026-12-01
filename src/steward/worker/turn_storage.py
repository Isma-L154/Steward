import json
from typing import Any

from steward.dependabot.reevaluation import EMPTY_TURN, Turn

_KEY = "reevaluation:turn"


class DurableObjectTurns:
    """Kept in the repository's own MergeQueue storage: an alarm that crashes loses its memory."""

    def __init__(self, storage: Any) -> None:
        self._storage = storage

    async def load(self) -> Turn:
        stored = await self._storage.get(_KEY)
        if stored is None:
            return EMPTY_TURN
        remaining, evaluations, moves = json.loads(stored)
        return Turn(tuple(remaining), evaluations, moves)

    async def save(self, turn: Turn) -> None:
        await self._storage.put(_KEY, json.dumps([turn.remaining, turn.evaluations, turn.moves]))
