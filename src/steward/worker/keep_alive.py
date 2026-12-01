import asyncio
from collections.abc import Coroutine
from typing import Any


async def finish_even_if_the_client_leaves[T](ctx: Any, work: Coroutine[Any, Any, T]) -> T:
    """Awaiting does not keep a handler alive: when the client disconnects the runtime cancels
    it, calls in flight included. Registered work gets 30 more seconds."""
    task = asyncio.ensure_future(work)
    ctx.waitUntil(task)
    return await task
