from dataclasses import dataclass
from enum import StrEnum

from steward.dependabot.pushes import PushTrust
from steward.dependabot.update_type import UpdateType
from steward.dependabot.verdict import Verdict

MAJOR_READY = "major-ready"
MAJOR_BROKEN = "major-broken"
UPDATE_BROKEN = "update-broken"
UPDATE_BLOCKED = "update-blocked"
MANAGED_LABELS = frozenset({MAJOR_READY, MAJOR_BROKEN, UPDATE_BROKEN, UPDATE_BLOCKED})


class Kind(StrEnum):
    NOTHING = "nothing"
    LABEL = "label"
    UPDATE_BRANCH = "update_branch"
    MERGE = "merge"


@dataclass(frozen=True)
class Decision:
    kind: Kind
    label: str | None = None
    # Nothing blocks the update any more, so any managed label on it is out of date.
    clears_labels: bool = False


@dataclass(frozen=True)
class Facts:
    authored_by_dependabot: bool
    pushes: PushTrust
    open: bool
    update_type: UpdateType
    verdict: Verdict
    has_required_checks: bool
    mergeable: bool | None
    behind_by: int
    branch_update_requested: bool
    updated_by_steward: bool


_NOTHING = Decision(Kind.NOTHING)
_MAJOR_LABELS = {Verdict.GREEN: MAJOR_READY, Verdict.RED: MAJOR_BROKEN}


def decide(facts: Facts) -> Decision:
    if not (facts.authored_by_dependabot and facts.open):
        return _NOTHING
    # Someone else pushed to the update's branch: it is not Dependabot's change any more.
    if facts.pushes is PushTrust.UNTRUSTED:
        return Decision(Kind.LABEL, UPDATE_BLOCKED)
    if facts.pushes is PushTrust.UNKNOWN:
        return _NOTHING
    if facts.update_type is UpdateType.MAJOR:
        return _decide_major(facts.verdict)
    return _decide_minor_or_patch(facts)


def _decide_major(verdict: Verdict) -> Decision:
    label = _MAJOR_LABELS.get(verdict)
    return _NOTHING if label is None else Decision(Kind.LABEL, label)


def _decide_minor_or_patch(facts: Facts) -> Decision:
    if facts.verdict is Verdict.RED:
        return Decision(Kind.LABEL, UPDATE_BROKEN)
    # Dependabot rebases a conflicting update by itself, but never one whose branch someone else
    # pushed to, so after Steward's own branch update only the owner can move it.
    if facts.mergeable is False and facts.updated_by_steward:
        return Decision(Kind.LABEL, UPDATE_BLOCKED)
    if (
        facts.verdict is Verdict.PENDING
        and facts.mergeable is True
        and not facts.branch_update_requested
    ):
        return Decision(Kind.NOTHING, clears_labels=True)
    # Without required checks nothing guarantees CI ran, so the App fails closed.
    if (
        facts.verdict is Verdict.PENDING
        or not facts.has_required_checks
        or facts.mergeable is not True
    ):
        return _NOTHING
    if facts.behind_by > 0:
        return _NOTHING if facts.branch_update_requested else Decision(Kind.UPDATE_BRANCH)
    return Decision(Kind.MERGE)
