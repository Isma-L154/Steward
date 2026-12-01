import asyncio
from collections.abc import Awaitable
from typing import Any

import pytest

from steward.worker.keep_alive import finish_even_if_the_client_leaves


class FakeContext:
    """`ctx.waitUntil`: the runtime keeps whatever it is given running after a disconnect."""

    def __init__(self) -> None:
        self.kept: list[Awaitable[Any]] = []

    def waitUntil(self, work: Awaitable[Any]) -> None:  # noqa: N802 - the runtime's name
        self.kept.append(work)


async def test_the_work_is_registered_before_it_starts() -> None:
    ctx, registered = FakeContext(), []

    async def work() -> str:
        registered.append(len(ctx.kept))
        return "done"

    assert await finish_even_if_the_client_leaves(ctx, work()) == "done"
    assert registered == [1]


async def test_what_is_registered_is_the_work_itself() -> None:
    ctx, finished = FakeContext(), asyncio.Event()

    async def work() -> str:
        await asyncio.sleep(0)
        finished.set()
        return "done"

    await finish_even_if_the_client_leaves(ctx, work())
    assert await ctx.kept[0] == "done"
    assert finished.is_set()


async def test_a_failure_still_reaches_the_caller() -> None:
    async def work() -> None:
        raise RuntimeError("boom")

    with pytest.raises(RuntimeError, match="boom"):
        await finish_even_if_the_client_leaves(FakeContext(), work())
