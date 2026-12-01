from collections.abc import Sequence

from steward.dependabot.decision import MANAGED_LABELS
from steward.github.models import OpenUpdate


def next_turns(updates: Sequence[OpenUpdate], base: str, turns: int) -> list[OpenUpdate]:
    """Which open updates a push to `base` re-evaluates. Its own go first, but one turn is kept
    for the other branches, since a push to theirs may wake nothing. Updates already labelled
    are waiting for the owner, so they only take turns nobody else needs.
    """
    movable = [update for update in updates if not update.labels & MANAGED_LABELS]
    waiting = [update for update in updates if update.labels & MANAGED_LABELS]
    own = [update for update in movable if update.base_ref == base]
    others = [update for update in movable if update.base_ref != base]
    kept = turns - 1
    order = own[:kept] + others[:1] + own[kept:] + others[1:] + waiting
    return order[:turns]
