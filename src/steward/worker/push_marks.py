from typing import Any

from steward.dependabot.reevaluation import setup_retry_delay_ms

_PUSHED = "reevaluation:pushed"
_HANDLED = "reevaluation:handled"
_RETRIES = "reevaluation:retries"


class PushMarks:
    """Which pushes the alarm still owes. Pushes are counted and the alarm records how far it got,
    and neither is ever deleted, so a push that lands between a read and a write of the alarm still
    counts as owed: an event can be delivered between two storage calls."""

    def __init__(self, storage: Any) -> None:
        self._storage = storage

    async def mark(self) -> None:
        await self._storage.put(_PUSHED, await self._count(_PUSHED) + 1)
        # Every push gets the whole set of retries, not what an earlier one left.
        await self._storage.delete(_RETRIES)

    async def owed(self) -> int | None:
        """The pushes counted so far, if any is still owed."""
        pushed = await self._count(_PUSHED)
        return pushed if pushed > await self._count(_HANDLED) else None

    async def handled(self, owed: int | None) -> None:
        if owed is not None and owed > await self._count(_HANDLED):
            await self._storage.put(_HANDLED, owed)
        await self._storage.delete(_RETRIES)

    async def failed(self, owed: int | None, now_ms: int) -> int | None:
        """When the alarm should run again, or None to wait for the next push."""
        if await self.owed() != owed:
            # A push arrived during the run: it is due now, with its own retries.
            await self._storage.delete(_RETRIES)
            return now_ms
        retries = await self._count(_RETRIES)
        delay = setup_retry_delay_ms(retries)
        if delay is None:
            await self.handled(owed)
            return None
        await self._storage.put(_RETRIES, retries + 1)
        return now_ms + delay

    async def _count(self, key: str) -> int:
        return int(await self._storage.get(key) or 0)
