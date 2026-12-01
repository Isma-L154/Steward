from typing import Any

_KEY = "last-turn"


class DurableObjectTurnMemory:
    """Kept in the repository's own MergeQueue storage, so the key needs no repo prefix."""

    def __init__(self, storage: Any) -> None:
        self._storage = storage

    async def last(self) -> int | None:
        number = await self._storage.get(_KEY)
        return int(number) if number else None

    async def remember(self, number: int) -> None:
        await self._storage.put(_KEY, number)
