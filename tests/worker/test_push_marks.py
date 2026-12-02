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


async def test_a_push_is_owed_until_its_turn_started() -> None:
    marks = PushMarks(FakeStorage())
    assert await marks.owed() is None
    await marks.mark()
    seen = await marks.owed()
    assert seen is not None
    await marks.handled(seen)
    assert await marks.owed() is None


async def test_a_push_during_a_run_is_not_cleared_by_it() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.owed()
    await marks.mark()
    await marks.handled(seen)
    assert await marks.owed() is not None


async def test_a_failed_start_is_retried_three_times_then_the_push_is_dropped() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.owed()
    delays = [await marks.failed(seen, NOW) for _ in range(4)]
    assert delays == [NOW + 30_000, NOW + 120_000, NOW + 480_000, None]
    assert await marks.owed() is None


async def test_every_push_gets_all_its_retries() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.owed()
    for _ in range(3):
        await marks.failed(seen, NOW)
    await marks.mark()
    assert await marks.failed(await marks.owed(), NOW) == NOW + 30_000


async def test_a_push_during_a_failing_run_runs_now() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.owed()
    await marks.failed(seen, NOW)
    await marks.mark()
    assert await marks.failed(seen, NOW) == NOW
    assert await marks.failed(await marks.owed(), NOW) == NOW + 30_000


async def test_a_run_that_starts_resets_the_retries() -> None:
    marks = PushMarks(FakeStorage())
    await marks.mark()
    seen = await marks.owed()
    await marks.failed(seen, NOW)
    await marks.handled(seen)
    assert await marks.failed(None, NOW) == NOW + 30_000


async def test_a_turn_that_fails_to_go_on_is_retried_without_a_push() -> None:
    marks = PushMarks(FakeStorage())
    assert await marks.failed(None, NOW) == NOW + 30_000


async def test_a_push_landing_between_the_alarms_read_and_write_is_still_owed() -> None:
    storage = FakeStorage()
    marks = PushMarks(storage)
    await marks.mark()
    owed = await marks.owed()
    # The push reads the counter, the alarm records it handled, then the push writes.
    counted = storage.values["reevaluation:pushed"]
    await marks.handled(owed)
    storage.values["reevaluation:pushed"] = counted + 1
    assert await marks.owed() is not None


async def test_two_pushes_that_count_the_same_number_are_still_owed() -> None:
    storage = FakeStorage()
    marks = PushMarks(storage)
    await marks.mark()
    owed = await marks.owed()
    assert owed is not None
    await marks.handled(owed)
    storage.values["reevaluation:pushed"] = owed + 1
    storage.values["reevaluation:pushed"] = owed + 1
    assert await marks.owed() == owed + 1


async def test_what_was_handled_never_goes_back() -> None:
    marks = PushMarks(FakeStorage())
    for _ in range(3):
        await marks.mark()
    await marks.handled(3)
    await marks.handled(1)
    assert await marks.owed() is None
