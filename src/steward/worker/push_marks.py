from typing import Any

from steward.dependabot.reevaluation import setup_retry_delay_ms

_PUSHED = "reevaluation:pushed"
_RETRIES = "reevaluation:retries"


class PushMarks:
    """What the pushes left for the alarm. The mark is a counter, so a push that arrives while a
    run is going is never taken for the one that run handled."""

    def __init__(self, storage: Any) -> None:
        self._storage = storage

    async def mark(self) -> None:
        pushes = int(await self._storage.get(_PUSHED) or 0)
        await self._storage.put(_PUSHED, pushes + 1)
        # Every push gets the whole set of retries, not what an earlier one left.
        await self._storage.delete(_RETRIES)

    async def seen(self) -> int | None:
        stored = await self._storage.get(_PUSHED)
        return None if stored is None else int(stored)

    async def started(self, seen: int | None) -> None:
        if seen is not None and await self.seen() == seen:
            await self._storage.delete(_PUSHED)
        await self._storage.delete(_RETRIES)

    async def failed(self, seen: int | None, now_ms: int) -> int | None:
        """When the alarm should run again, or None to wait for the next push."""
        if await self.seen() != seen:
            # A push arrived during the run: it is due now, with its own retries.
            await self._storage.delete(_RETRIES)
            return now_ms
        retries = int(await self._storage.get(_RETRIES) or 0)
        delay = setup_retry_delay_ms(retries)
        if delay is None:
            if seen is not None:
                await self._storage.delete(_PUSHED)
            await self._storage.delete(_RETRIES)
            return None
        await self._storage.put(_RETRIES, retries + 1)
        return now_ms + delay
