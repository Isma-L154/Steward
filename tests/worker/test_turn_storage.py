from hypothesis import given
from hypothesis import strategies as st

from steward.dependabot.reevaluation import EMPTY_TURN, Turn
from steward.worker.turn_storage import DurableObjectTurns


class FakeStorage:
    def __init__(self) -> None:
        self.values: dict[str, str] = {}

    async def get(self, key: str) -> str | None:
        return self.values.get(key)

    async def put(self, key: str, value: str) -> None:
        self.values[key] = value


async def test_nothing_stored_is_an_empty_turn() -> None:
    assert await DurableObjectTurns(FakeStorage()).load() == EMPTY_TURN


@given(
    st.builds(
        Turn,
        remaining=st.lists(st.integers(1, 10**6)).map(tuple),
        evaluations=st.integers(0, 10),
        moves=st.integers(0, 2),
    )
)
async def test_a_turn_survives_a_restart(turn: Turn) -> None:
    storage = FakeStorage()
    await DurableObjectTurns(storage).save(turn)
    assert await DurableObjectTurns(storage).load() == turn
