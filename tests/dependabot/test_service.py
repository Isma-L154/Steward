from dataclasses import replace
from typing import Any

import pytest

from steward.dependabot.decision import Decision, Kind
from steward.dependabot.service import DependabotService
from steward.github.models import BranchActivity, BranchPush, BranchUpdate, Commit, MergeMethod
from tests.dependabot.fakes import (
    DEPENDABOT,
    REPO,
    STEWARD,
    FakeGitHub,
    FakeMemory,
    dependabot_pr,
    failure,
    major_commit,
    minor_commit,
    no_sleep,
    success,
)


def _service(github: FakeGitHub, memory: FakeMemory | None = None) -> DependabotService:
    return DependabotService(github, memory or FakeMemory(), no_sleep, STEWARD)


async def test_green_minor_is_approved_then_merged_with_the_head_sha() -> None:
    github = FakeGitHub()
    decision = await _service(github).evaluate(REPO, 7)
    assert decision == Decision(Kind.MERGE)
    assert github.writes == [("approve", 7, "abc"), ("merge", 7, "abc", "squash")]


@pytest.mark.parametrize(
    ("methods", "allowed", "used"),
    [
        (["squash", "merge", "rebase"], {"squash", "merge", "rebase"}, "squash"),
        (["squash", "merge", "rebase"], {"merge"}, "merge"),
        (["squash", "merge", "rebase"], {"rebase", "merge"}, "merge"),
        (["merge"], {"squash", "merge"}, "merge"),
        (["rebase"], {"squash", "merge", "rebase"}, "rebase"),
    ],
)
async def test_merge_uses_a_method_both_the_repository_and_the_base_allow(
    methods: list[MergeMethod], allowed: set[MergeMethod], used: str
) -> None:
    github = FakeGitHub(methods=methods, allowed_methods=frozenset(allowed))
    await _service(github).evaluate(REPO, 7)
    assert github.writes[-1] == ("merge", 7, "abc", used)


@pytest.mark.parametrize(
    ("methods", "allowed"), [(["squash"], {"merge"}), ([], {"merge"}), (["squash"], set())]
)
async def test_no_common_merge_method_touches_nothing(
    methods: list[MergeMethod], allowed: set[MergeMethod]
) -> None:
    github = FakeGitHub(
        pr=dependabot_pr(labels=frozenset({"update-broken"})),
        methods=methods,
        allowed_methods=frozenset(allowed),
    )
    await _service(github).evaluate(REPO, 7)
    assert github.writes == []


@pytest.mark.parametrize(
    "change",
    [{"base_ref": "release/1.x"}, {"head_sha": "def"}, {"state": "closed"}, {"draft": True}],
)
async def test_an_update_that_changed_after_being_judged_is_neither_approved_nor_merged(
    change: dict[str, Any],
) -> None:
    pr = dependabot_pr(labels=frozenset({"update-broken"}))
    github = FakeGitHub(pr=pr, pr_once_judged=replace(pr, **change))
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [("remove_label", 7, "update-broken")]


@pytest.mark.parametrize("change", [{"mergeable": None}, {"labels": frozenset({"other"})}])
async def test_changes_that_do_not_matter_do_not_stop_the_merge(change: dict[str, Any]) -> None:
    pr = dependabot_pr()
    github = FakeGitHub(pr=pr, pr_once_judged=replace(pr, **change))
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [("approve", 7, "abc"), ("merge", 7, "abc", "squash")]


async def test_extra_commit_by_someone_else_blocks_everything() -> None:
    github = FakeGitHub(commits=[minor_commit(), Commit(author="Isma-L154", message="tweak")])
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


async def test_commit_without_github_author_blocks_everything() -> None:
    github = FakeGitHub(commits=[minor_commit(), Commit(author=None, message="tweak")])
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


async def test_pr_not_opened_by_dependabot_does_nothing() -> None:
    github = FakeGitHub(pr=dependabot_pr(author="Isma-L154"))
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


async def test_draft_pr_does_nothing() -> None:
    github = FakeGitHub(pr=dependabot_pr(draft=True))
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


async def test_merge_clears_a_stale_update_broken_label() -> None:
    github = FakeGitHub(pr=dependabot_pr(labels=frozenset({"update-broken", "dependencies"})))
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [
        ("remove_label", 7, "update-broken"),
        ("approve", 7, "abc"),
        ("merge", 7, "abc", "squash"),
    ]


async def test_major_green_gets_major_ready_and_loses_major_broken() -> None:
    github = FakeGitHub(
        pr=dependabot_pr(labels=frozenset({"major-broken"})), commits=[major_commit()]
    )
    assert await _service(github).evaluate(REPO, 7) == Decision(Kind.LABEL, "major-ready")
    assert github.writes == [("add_label", 7, "major-ready"), ("remove_label", 7, "major-broken")]


async def test_major_is_never_merged_even_when_green() -> None:
    github = FakeGitHub(commits=[major_commit()])
    await _service(github).evaluate(REPO, 7)
    assert all(write[0] not in {"approve", "merge"} for write in github.writes)


async def test_red_minor_gets_update_broken() -> None:
    github = FakeGitHub(checks=[failure("test")])
    assert await _service(github).evaluate(REPO, 7) == Decision(Kind.LABEL, "update-broken")
    assert github.writes == [("add_label", 7, "update-broken")]


async def test_label_already_present_is_not_added_again() -> None:
    github = FakeGitHub(
        pr=dependabot_pr(labels=frozenset({"major-ready"})), commits=[major_commit()]
    )
    await _service(github).evaluate(REPO, 7)
    assert github.writes == []


async def test_behind_updates_the_branch_once_per_head_sha() -> None:
    github = FakeGitHub(behind=3)
    memory = FakeMemory()
    assert (await _service(github, memory).evaluate(REPO, 7)).kind is Kind.UPDATE_BRANCH
    assert (await _service(github, memory).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == [("update_branch", 7, "abc")]


async def test_new_head_after_an_update_can_be_updated_again() -> None:
    memory = FakeMemory()
    await _service(FakeGitHub(behind=3), memory).evaluate(REPO, 7)
    updated = BranchActivity((BranchPush(STEWARD, "def"), BranchPush(DEPENDABOT, "abc")), True)
    github = FakeGitHub(pr=dependabot_pr(head_sha="def"), behind=1, activity=updated)
    assert (await _service(github, memory).evaluate(REPO, 7)).kind is Kind.UPDATE_BRANCH


async def test_refused_branch_update_is_not_remembered() -> None:
    memory = FakeMemory()
    await _service(FakeGitHub(behind=3, update_result=BranchUpdate.NOT_NOW), memory).evaluate(
        REPO, 7
    )
    github = FakeGitHub(behind=3)
    assert (await _service(github, memory).evaluate(REPO, 7)).kind is Kind.UPDATE_BRANCH


async def test_stewards_own_branch_update_commit_does_not_block_the_merge() -> None:
    github = FakeGitHub(commits=[minor_commit(), Commit(author=STEWARD, message="Merge main")])
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.MERGE


async def test_a_conflict_after_stewards_branch_update_is_labelled_blocked() -> None:
    merge = Commit(author=STEWARD, message="Merge branch 'main' into dependabot/uv/httpx-0.28.1")
    github = FakeGitHub(
        pr=dependabot_pr(mergeable=False, labels=frozenset({"update-broken"})),
        commits=[minor_commit(), merge],
        checks=[],
    )
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [
        ("add_label", 7, "update-blocked"),
        ("remove_label", 7, "update-broken"),
    ]


async def test_a_conflict_on_dependabots_own_branch_is_left_to_dependabot() -> None:
    github = FakeGitHub(pr=dependabot_pr(mergeable=False))
    await _service(github).evaluate(REPO, 7)
    assert github.writes == []


async def test_an_accepted_branch_update_clears_update_broken_only() -> None:
    # GitHub accepts it before doing it, and may still fail: whatever blocked it may still hold.
    labels = frozenset({"update-blocked", "update-broken", "dependencies"})
    github = FakeGitHub(pr=dependabot_pr(labels=labels), behind=1)
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [
        ("update_branch", 7, "abc"),
        ("remove_label", 7, "update-broken"),
    ]


async def test_an_update_that_can_move_again_loses_its_stale_labels() -> None:
    labels = frozenset({"update-blocked", "update-broken"})
    github = FakeGitHub(pr=dependabot_pr(labels=labels), checks=[])
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [
        ("remove_label", 7, "update-blocked"),
        ("remove_label", 7, "update-broken"),
    ]


async def test_an_update_waiting_for_its_branch_update_keeps_its_labels() -> None:
    labels = frozenset({"update-blocked"})
    memory = FakeMemory({(REPO.full_name, 7, "abc")})
    github = FakeGitHub(pr=dependabot_pr(labels=labels), behind=1, checks=[])
    await _service(github, memory).evaluate(REPO, 7)
    assert github.writes == []


@pytest.mark.parametrize("result", [BranchUpdate.NOT_NOW, BranchUpdate.FORBIDDEN])
async def test_a_refused_branch_update_keeps_the_labels(result: BranchUpdate) -> None:
    labels = frozenset({"update-blocked", "update-broken"})
    github = FakeGitHub(pr=dependabot_pr(labels=labels), behind=1, update_result=result)
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [("update_branch", 7, "abc")]


async def test_already_merged_pr_does_nothing() -> None:
    github = FakeGitHub(pr=dependabot_pr(state="closed", mergeable=None))
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


async def test_unknown_mergeable_is_reread_three_times_then_nothing() -> None:
    github = FakeGitHub(mergeable_sequence=[None, None, None, None])
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.pull_request_reads == 4
    assert github.writes == []


async def test_mergeable_resolving_on_reread_merges() -> None:
    github = FakeGitHub(mergeable_sequence=[None, True])
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.MERGE
    # Two to learn `mergeable`, one right before approving.
    assert github.pull_request_reads == 3


async def test_failed_merge_call_is_reported_not_raised() -> None:
    github = FakeGitHub(merge_succeeds=False)
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.MERGE
    assert github.writes[-1] == ("merge", 7, "abc", "squash")


async def test_no_required_checks_never_merges() -> None:
    github = FakeGitHub(required=frozenset(), checks=[success("test")])
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


NON_MAIN_BASES = pytest.mark.parametrize("base", ["development", "release/1.x"])


@NON_MAIN_BASES
async def test_green_minor_merges_into_its_own_base(base: str) -> None:
    github = FakeGitHub(pr=dependabot_pr(base_ref=base))
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.MERGE
    assert github.writes == [("approve", 7, "abc"), ("merge", 7, "abc", "squash")]


@NON_MAIN_BASES
async def test_checks_required_on_another_branch_never_allow_a_merge(base: str) -> None:
    github = FakeGitHub(
        pr=dependabot_pr(base_ref=base), required=frozenset(), other_required=frozenset({"test"})
    )
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


@NON_MAIN_BASES
async def test_check_required_only_on_the_base_must_have_reported(base: str) -> None:
    github = FakeGitHub(
        pr=dependabot_pr(base_ref=base),
        required=frozenset({"test", "db"}),
        other_required=frozenset({"test"}),
    )
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []


@NON_MAIN_BASES
async def test_behind_its_own_base_updates_the_branch(base: str) -> None:
    github = FakeGitHub(pr=dependabot_pr(base_ref=base), behind=1)
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.UPDATE_BRANCH
    assert github.writes == [("update_branch", 7, "abc")]


@NON_MAIN_BASES
async def test_behind_another_branch_does_not_hold_the_merge(base: str) -> None:
    github = FakeGitHub(pr=dependabot_pr(base_ref=base), other_behind=77)
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.MERGE


@NON_MAIN_BASES
async def test_major_into_another_base_is_only_labelled(base: str) -> None:
    github = FakeGitHub(pr=dependabot_pr(base_ref=base), commits=[major_commit()])
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [("add_label", 7, "major-ready")]


async def test_open_updates_are_all_evaluated() -> None:
    github = FakeGitHub(open_numbers=[3, 5])
    decisions = await _service(github).evaluate_open(REPO)
    # Each is read again right before approving.
    assert github.read_numbers == [3, 3, 5, 5]
    assert [d.kind for d in decisions] == [Kind.MERGE, Kind.MERGE]


async def test_at_most_two_open_updates_are_evaluated_per_push() -> None:
    github = FakeGitHub(open_numbers=[1, 2, 3, 4, 5, 6])
    assert len(await _service(github).evaluate_open(REPO)) == 2
    assert github.read_numbers == [1, 1, 2, 2]


async def test_no_open_updates_evaluates_nothing() -> None:
    github = FakeGitHub(open_numbers=[])
    assert await _service(github).evaluate_open(REPO) == []
    assert github.writes == []


async def test_nothing_stands_between_the_last_read_and_the_approval() -> None:
    github = FakeGitHub(pr=dependabot_pr(labels=frozenset({"update-broken", "major-ready"})))
    await _service(github).evaluate(REPO, 7)
    assert [write[0] for write in github.writes] == [
        "remove_label",
        "remove_label",
        "approve",
        "merge",
    ]
    assert github.writes_at_last_read == 2


async def test_forbidden_branch_update_labels_the_pr_and_is_not_remembered() -> None:
    memory = FakeMemory()
    github = FakeGitHub(behind=3, update_result=BranchUpdate.FORBIDDEN)
    await _service(github, memory).evaluate(REPO, 7)
    assert github.writes == [("update_branch", 7, "abc"), ("add_label", 7, "update-blocked")]
    assert memory.requested == set()


async def test_forbidden_update_does_not_label_twice() -> None:
    github = FakeGitHub(
        pr=dependabot_pr(labels=frozenset({"update-blocked"})),
        behind=3,
        update_result=BranchUpdate.FORBIDDEN,
    )
    await _service(github).evaluate(REPO, 7)
    assert github.writes == [("update_branch", 7, "abc")]


async def test_merge_clears_update_blocked() -> None:
    github = FakeGitHub(pr=dependabot_pr(labels=frozenset({"update-blocked"})))
    await _service(github).evaluate(REPO, 7)
    assert github.writes[0] == ("remove_label", 7, "update-blocked")


async def test_spoofed_commit_pushed_by_someone_else_is_blocked_not_approved() -> None:
    # Every commit claims Dependabot as author; the activity shows who really pushed.
    pushed = BranchActivity(
        (BranchPush("mallory", "abc"), BranchPush(DEPENDABOT, "old")), complete=True
    )
    github = FakeGitHub(activity=pushed)
    decision = await _service(github).evaluate(REPO, 7)
    assert decision == Decision(Kind.LABEL, "update-blocked")
    assert github.writes == [("add_label", 7, "update-blocked")]
    assert github.activity_branches == ["dependabot/uv/httpx-0.28.1"]


async def test_branch_updated_by_steward_is_still_trusted() -> None:
    pushed = BranchActivity(
        (BranchPush(STEWARD, "abc"), BranchPush(DEPENDABOT, "old")), complete=True
    )
    github = FakeGitHub(activity=pushed)
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.MERGE


async def test_dependabot_force_push_restores_trust_after_owner_branch_updates() -> None:
    activity = BranchActivity(
        (
            BranchPush(DEPENDABOT, "abc", replaces_branch=True),
            BranchPush("Isma-L154", "merge3"),
            BranchPush("Isma-L154", "merge2"),
            BranchPush("Isma-L154", "merge1"),
            BranchPush(DEPENDABOT, "old", replaces_branch=True),
        ),
        complete=True,
    )
    github = FakeGitHub(pr=dependabot_pr(labels=frozenset({"update-blocked"})), activity=activity)
    assert await _service(github).evaluate(REPO, 7) == Decision(Kind.MERGE)
    assert github.writes == [
        ("remove_label", 7, "update-blocked"),
        ("approve", 7, "abc"),
        ("merge", 7, "abc", "squash"),
    ]


async def test_activity_behind_the_head_waits() -> None:
    github = FakeGitHub(activity=BranchActivity((BranchPush(DEPENDABOT, "old"),), True))
    assert (await _service(github).evaluate(REPO, 7)).kind is Kind.NOTHING
    assert github.writes == []
