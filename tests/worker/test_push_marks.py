from typing import Any

from steward.worker.push_marks import PushMarks

NOW = 1_000_000


class FakeStorage:
    def __init__(self) -> None:
        self.values: dict[str, Any] = {}

    async def get(self, key: str) -> Any:
        return self.values.get(key)

    async def put(self, key: str, value: Any) -> None:
        self.values[key] = value

    async def delete(self, key: str) -> None:
        self.values.pop(key, None)


async def test_a_push_is_seen_until_its_turn_started() -> None:
    marks = PushMarks(FakeStorage())
    assert await marks.seen() is None
    await marks.mark()
    seen = await marks.seen()
    assert seen is not None
    await marks.started(seen)
    assert await marks.seen() is None


async def test_a_push_during_a_run_is_not_cleared_by_it() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.seen()
    await marks.mark()
    await marks.started(seen)
    assert await marks.seen() is not None


async def test_a_failed_start_is_retried_three_times_then_the_push_is_dropped() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.seen()
    delays = [await marks.failed(seen, NOW) for _ in range(4)]
    assert delays == [NOW + 30_000, NOW + 120_000, NOW + 480_000, None]
    assert await marks.seen() is None


async def test_every_push_gets_all_its_retries() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.seen()
    for _ in range(3):
        await marks.failed(seen, NOW)
    await marks.mark()
    assert await marks.failed(await marks.seen(), NOW) == NOW + 30_000


async def test_a_push_during_a_failing_run_runs_now() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.seen()
    await marks.failed(seen, NOW)
    await marks.mark()
    assert await marks.failed(seen, NOW) == NOW
    assert await marks.failed(await marks.seen(), NOW) == NOW + 30_000


async def test_a_run_that_starts_resets_the_retries() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.seen()
    await marks.failed(seen, NOW)
    await marks.started(seen)
    assert await marks.failed(None, NOW) == NOW + 30_000


async def test_a_turn_that_fails_to_go_on_is_retried_without_a_push() -> None:
    marks = PushMarks(FakeStorage())
    assert await marks.failed(None, NOW) == NOW + 30_000
