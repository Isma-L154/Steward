from typing import Any

import pytest
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey

from steward.dependabot.ports import DependabotGitHub
from steward.github.api import GitHubApi
from steward.github.app_auth import InstallationTokens
from steward.github.client import GitHubClient
from steward.github.http import GitHubError
from steward.github.models import (
    MERGE_METHODS,
    BranchActivity,
    BranchPush,
    BranchRules,
    BranchUpdate,
    CheckResult,
    CheckState,
    Commit,
    InstalledRepo,
    PullRequest,
    RepoRef,
)
from tests.github.fake_http import FakeHttp
from tests.github.signer import CryptographySigner

REPO = RepoRef("Isma-L154", "nextsode")
BASE = "/repos/Isma-L154/nextsode"
FAR_FUTURE = "2099-01-01T00:00:00Z"


@pytest.fixture
def http() -> FakeHttp:
    fake = FakeHttp()
    fake.on(
        "POST",
        "/app/installations/42/access_tokens",
        201,
        {"token": "ghs_x", "expires_at": FAR_FUTURE},
    )
    return fake


@pytest.fixture
def client(http: FakeHttp, rsa_key: RSAPrivateKey) -> GitHubClient:
    signer = CryptographySigner(rsa_key)
    tokens = InstallationTokens(http, "123", signer, lambda: 1_792_324_800.0)
    return GitHubClient(GitHubApi(http, tokens, 42))


def _api_requests(http: FakeHttp) -> list[Any]:
    return [r for r in http.requests if not r.path.startswith("/app/")]


def test_client_satisfies_the_dependabot_port(client: GitHubClient) -> None:
    port: DependabotGitHub = client
    assert port is client


async def test_every_request_carries_the_api_headers(http: FakeHttp, client: GitHubClient) -> None:
    http.on("GET", f"{BASE}/compare/main...abc", body={"behind_by": 0})
    await client.behind_by(REPO, "main", "abc")
    headers = _api_requests(http)[0].headers
    assert headers["Authorization"] == "Bearer ghs_x"
    assert headers["Accept"] == "application/vnd.github+json"
    assert headers["X-GitHub-Api-Version"] == "2022-11-28"
    assert headers["User-Agent"] == "steward"


async def test_pull_request_is_mapped(http: FakeHttp, client: GitHubClient) -> None:
    http.on(
        "GET",
        f"{BASE}/pulls/7",
        body={
            "number": 7,
            "state": "open",
            "draft": False,
            "user": {"login": "dependabot[bot]"},
            "head": {"sha": "abc", "ref": "dependabot/uv/x"},
            "base": {"ref": "main"},
            "mergeable": None,
            "labels": [{"name": "dependencies"}, {"name": "major-ready"}],
        },
    )
    assert await client.pull_request(REPO, 7) == PullRequest(
        number=7,
        state="open",
        draft=False,
        author="dependabot[bot]",
        head_sha="abc",
        head_ref="dependabot/uv/x",
        base_ref="main",
        mergeable=None,
        labels=frozenset({"dependencies", "major-ready"}),
    )


async def test_commits_map_author_login_and_null_author(
    http: FakeHttp, client: GitHubClient
) -> None:
    http.on(
        "GET",
        f"{BASE}/pulls/7/commits",
        body=[
            {"author": {"login": "dependabot[bot]"}, "commit": {"message": "Bump a"}},
            {"author": None, "commit": {"message": "manual"}},
        ],
    )
    assert await client.pull_request_commits(REPO, 7) == [
        Commit("dependabot[bot]", "Bump a"),
        Commit(None, "manual"),
    ]


async def test_required_checks_union_rulesets_and_classic_protection(
    http: FakeHttp, client: GitHubClient
) -> None:
    http.on(
        "GET",
        f"{BASE}/rules/branches/main",
        body=[
            {"type": "deletion"},
            {
                "type": "required_status_checks",
                "parameters": {
                    "required_status_checks": [{"context": "lint"}, {"context": "test"}]
                },
            },
        ],
    )
    http.on(
        "GET",
        f"{BASE}/branches/main/protection/required_status_checks",
        body={"contexts": ["semgrep"], "checks": [{"context": "worker", "app_id": 15368}]},
    )
    rules = await client.branch_rules(REPO, "main")
    assert rules.required_checks == {"lint", "test", "semgrep", "worker"}


async def test_required_checks_tolerates_404_from_classic_protection(
    http: FakeHttp, client: GitHubClient
) -> None:
    http.on("GET", f"{BASE}/rules/branches/main", body=[])
    http.on(
        "GET",
        f"{BASE}/branches/main/protection/required_status_checks",
        404,
        {"message": "Not Found"},
    )
    assert await client.branch_rules(REPO, "main") == BranchRules(frozenset(), MERGE_METHODS)


async def test_check_runs_and_statuses_map_to_states(http: FakeHttp, client: GitHubClient) -> None:
    def run(name: str, status: str, conclusion: str | None) -> dict[str, Any]:
        return {"name": name, "status": status, "conclusion": conclusion}

    http.on(
        "GET",
        f"{BASE}/commits/abc/check-runs",
        body={
            "check_runs": [
                run("a", "completed", "success"),
                run("b", "completed", "neutral"),
                run("c", "completed", "skipped"),
                run("d", "completed", "failure"),
                run("e", "completed", "cancelled"),
                run("f", "in_progress", None),
                run("g", "queued", None),
            ]
        },
    )
    http.on(
        "GET",
        f"{BASE}/commits/abc/status",
        body={
            "statuses": [
                {"context": "s1", "state": "success"},
                {"context": "s2", "state": "pending"},
                {"context": "s3", "state": "failure"},
                {"context": "s4", "state": "error"},
            ]
        },
    )
    ok, fail, wait = CheckState.SUCCESS, CheckState.FAILURE, CheckState.PENDING
    assert await client.check_results(REPO, "abc") == [
        CheckResult("a", ok),
        CheckResult("b", ok),
        CheckResult("c", ok),
        CheckResult("d", fail),
        CheckResult("e", fail),
        CheckResult("f", wait),
        CheckResult("g", wait),
        CheckResult("s1", ok),
        CheckResult("s2", wait),
        CheckResult("s3", fail),
        CheckResult("s4", fail),
    ]


_SUITES = f"{BASE}/commits/abc/check-suites"


def _left_running(
    http: FakeHttp, conclusion: str | None = "success", status: str = "in_progress"
) -> None:
    run = {
        "name": "a",
        "status": status,
        "conclusion": conclusion,
        "check_suite": {"id": 1},
    }
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": [run]})
    http.on("GET", f"{BASE}/commits/abc/status", body={"statuses": []})


def _suite(suite_id: int, status: str, conclusion: str | None) -> dict[str, Any]:
    return {"id": suite_id, "status": status, "conclusion": conclusion}


async def _state(client: GitHubClient) -> CheckState:
    [result] = await client.check_results(REPO, "abc")
    return result.state


@pytest.mark.parametrize("conclusion", ["success", "neutral", "skipped"])
async def test_a_passing_run_left_running_in_a_finished_suite_passes(
    http: FakeHttp, client: GitHubClient, conclusion: str
) -> None:
    _left_running(http, conclusion)
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "success")]})
    assert await _state(client) is CheckState.SUCCESS


@pytest.mark.parametrize(
    "suites",
    [
        [],
        [_suite(1, "queued", None)],
        [_suite(1, "in_progress", "success")],
        [_suite(1, "completed", None)],
        [_suite(1, "completed", "failure")],
        [_suite(1, "completed", "cancelled")],
        [_suite(2, "completed", "success")],
        [_suite(1, "in_progress", None), _suite(2, "completed", "success")],
    ],
)
async def test_a_run_left_running_waits_unless_its_own_suite_passed(
    http: FakeHttp, client: GitHubClient, suites: list[dict[str, Any]]
) -> None:
    _left_running(http)
    http.on("GET", _SUITES, body={"check_suites": suites})
    assert await _state(client) is CheckState.PENDING


async def test_a_run_still_running_waits_and_costs_no_suites_call(
    http: FakeHttp, client: GitHubClient
) -> None:
    _left_running(http, None)
    assert await _state(client) is CheckState.PENDING
    assert _SUITES not in [request.path for request in http.requests]


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
async def test_a_failed_run_waits_in_a_suite_that_passed(
    http: FakeHttp, client: GitHubClient, conclusion: str | None
) -> None:
    _left_running(http, conclusion)
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "success")]})
    assert await _state(client) is CheckState.PENDING


@pytest.mark.parametrize("conclusion", ["failure", "cancelled", "timed_out"])
@pytest.mark.parametrize("suite_conclusion", ["failure", "cancelled", "timed_out"])
async def test_a_failed_run_left_running_in_a_failed_suite_fails(
    http: FakeHttp, client: GitHubClient, conclusion: str, suite_conclusion: str
) -> None:
    _left_running(http, conclusion)
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", suite_conclusion)]})
    assert await _state(client) is CheckState.FAILURE


@pytest.mark.parametrize(
    "suites",
    [
        [],
        [_suite(1, "in_progress", "failure")],
        [_suite(1, "completed", None)],
        [_suite(1, "completed", "success")],
        [_suite(2, "completed", "failure")],
    ],
)
async def test_a_failed_run_left_running_waits_unless_its_own_suite_failed(
    http: FakeHttp, client: GitHubClient, suites: list[dict[str, Any]]
) -> None:
    _left_running(http, "failure")
    http.on("GET", _SUITES, body={"check_suites": suites})
    assert await _state(client) is CheckState.PENDING


@pytest.mark.parametrize(
    ("other", "asked"),
    [
        (("completed", "success"), True),
        (("in_progress", None), True),
        (("completed", "failure"), False),
    ],
)
async def test_the_suites_are_read_for_a_failed_run_unless_another_already_failed(
    http: FakeHttp, client: GitHubClient, other: tuple[str, str | None], asked: bool
) -> None:
    left = {
        "name": "left",
        "status": "in_progress",
        "conclusion": "failure",
        "check_suite": {"id": 1},
    }
    rest = {"name": "other", "status": other[0], "conclusion": other[1]}
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": [left, rest]})
    http.on("GET", f"{BASE}/commits/abc/status", body={"statuses": []})
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "failure")]})
    results = await client.check_results(REPO, "abc")
    assert results[0].state is (CheckState.FAILURE if asked else CheckState.PENDING)
    assert (_SUITES in [request.path for request in http.requests]) is asked


async def test_a_failed_status_saves_the_suites_call(http: FakeHttp, client: GitHubClient) -> None:
    left = {
        "name": "left",
        "status": "in_progress",
        "conclusion": "failure",
        "check_suite": {"id": 1},
    }
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": [left]})
    http.on(
        "GET",
        f"{BASE}/commits/abc/status",
        body={"statuses": [{"context": "s", "state": "failure"}]},
    )
    results = await client.check_results(REPO, "abc")
    assert [result.state for result in results] == [CheckState.PENDING, CheckState.FAILURE]
    assert _SUITES not in [request.path for request in http.requests]


async def test_two_runs_left_running_in_one_suite_each_count_by_their_own_result(
    http: FakeHttp, client: GitHubClient
) -> None:
    def run(name: str, conclusion: str) -> dict[str, Any]:
        return {
            "name": name,
            "status": "in_progress",
            "conclusion": conclusion,
            "check_suite": {"id": 1},
        }

    runs = [run("passed", "success"), run("failed", "failure")]
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": runs})
    http.on("GET", f"{BASE}/commits/abc/status", body={"statuses": []})
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "failure")]})
    assert await client.check_results(REPO, "abc") == [
        CheckResult("passed", CheckState.PENDING),
        CheckResult("failed", CheckState.FAILURE),
    ]


async def test_a_run_left_running_that_names_no_suite_waits(
    http: FakeHttp, client: GitHubClient
) -> None:
    run = {"name": "a", "status": "in_progress", "conclusion": "success"}
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": [run]})
    http.on("GET", f"{BASE}/commits/abc/status", body={"statuses": []})
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "success")]})
    assert await _state(client) is CheckState.PENDING


async def test_a_run_left_running_vouches_for_no_other_run_of_its_suite(
    http: FakeHttp, client: GitHubClient
) -> None:
    def run(name: str, status: str, conclusion: str | None) -> dict[str, Any]:
        return {
            "name": name,
            "status": status,
            "conclusion": conclusion,
            "check_suite": {"id": 1},
        }

    runs = [
        run("left", "in_progress", "success"),
        run("running", "in_progress", None),
        run("failed", "completed", "failure"),
        run("failing", "in_progress", "failure"),
    ]
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": runs})
    http.on("GET", f"{BASE}/commits/abc/status", body={"statuses": []})
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "success")]})
    assert await client.check_results(REPO, "abc") == [
        CheckResult("left", CheckState.PENDING),
        CheckResult("running", CheckState.PENDING),
        CheckResult("failed", CheckState.FAILURE),
        CheckResult("failing", CheckState.PENDING),
    ]


@pytest.mark.parametrize("status", ["queued", "requested", "waiting", "pending"])
async def test_only_a_run_left_in_progress_can_count(
    http: FakeHttp, client: GitHubClient, status: str
) -> None:
    _left_running(http, status=status)
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "success")]})
    assert await _state(client) is CheckState.PENDING


@pytest.mark.parametrize(
    ("other", "statuses", "asked"),
    [
        (("completed", "success"), ["success"], True),
        (("completed", "success"), [], True),
        (("completed", "failure"), ["success"], False),
        (("in_progress", None), ["success"], False),
        (("completed", "success"), ["pending"], False),
        (("completed", "success"), ["failure"], False),
    ],
)
async def test_the_suites_are_read_only_when_they_can_change_the_verdict(
    http: FakeHttp,
    client: GitHubClient,
    other: tuple[str, str | None],
    statuses: list[str],
    asked: bool,
) -> None:
    left = {
        "name": "left",
        "status": "in_progress",
        "conclusion": "success",
        "check_suite": {"id": 1},
    }
    rest = {"name": "other", "status": other[0], "conclusion": other[1]}
    http.on("GET", f"{BASE}/commits/abc/check-runs", body={"check_runs": [left, rest]})
    body = {"statuses": [{"context": "s", "state": state} for state in statuses]}
    http.on("GET", f"{BASE}/commits/abc/status", body=body)
    http.on("GET", _SUITES, body={"check_suites": [_suite(1, "completed", "success")]})
    results = await client.check_results(REPO, "abc")
    assert results[0].state is (CheckState.SUCCESS if asked else CheckState.PENDING)
    assert (_SUITES in [request.path for request in http.requests]) is asked


async def test_behind_by(http: FakeHttp, client: GitHubClient) -> None:
    http.on("GET", f"{BASE}/compare/main...abc", body={"behind_by": 3, "ahead_by": 1})
    assert await client.behind_by(REPO, "main", "abc") == 3


@pytest.mark.parametrize(
    ("settings", "expected"),
    [
        ({}, ["squash", "merge", "rebase"]),
        ({"allow_squash_merge": False}, ["merge", "rebase"]),
        ({"allow_squash_merge": False, "allow_merge_commit": False}, ["rebase"]),
        ({"allow_rebase_merge": False, "allow_merge_commit": False}, ["squash"]),
        (
            {"allow_squash_merge": False, "allow_merge_commit": False, "allow_rebase_merge": False},
            [],
        ),
    ],
)
async def test_merge_methods_prefer_squash_then_merge_then_rebase(
    http: FakeHttp, client: GitHubClient, settings: dict[str, bool], expected: list[str]
) -> None:
    http.on("GET", BASE, body=settings)
    assert await client.merge_methods(REPO) == expected


def _pull_request_rule(*methods: str) -> dict[str, Any]:
    return {"type": "pull_request", "parameters": {"allowed_merge_methods": list(methods)}}


@pytest.mark.parametrize(
    ("rules", "expected"),
    [
        ([], {"squash", "merge", "rebase"}),
        ([{"type": "pull_request", "parameters": {}}], {"squash", "merge", "rebase"}),
        ([_pull_request_rule("merge")], {"merge"}),
        ([_pull_request_rule("merge", "squash"), _pull_request_rule("squash")], {"squash"}),
        ([_pull_request_rule("merge"), _pull_request_rule("squash")], set()),
        ([{"type": "pull_request"}], {"squash", "merge", "rebase"}),
        (
            [{"type": "pull_request", "parameters": {"allowed_merge_methods": None}}],
            {"squash", "merge", "rebase"},
        ),
        ([{"type": "required_linear_history"}], {"squash", "rebase"}),
        ([{"type": "deletion"}, {"type": "non_fast_forward"}], {"squash", "merge", "rebase"}),
        ([_pull_request_rule("merge", "something-new")], {"merge"}),
    ],
)
async def test_branch_rules_say_which_merge_methods_they_allow(
    http: FakeHttp, client: GitHubClient, rules: list[dict[str, Any]], expected: set[str]
) -> None:
    http.on("GET", f"{BASE}/rules/branches/main", body=rules)
    http.on("GET", f"{BASE}/branches/main/protection/required_status_checks", 404, {})
    assert (await client.branch_rules(REPO, "main")).merge_methods == expected


async def test_approve_sends_commit_and_event(http: FakeHttp, client: GitHubClient) -> None:
    http.on("POST", f"{BASE}/pulls/7/reviews", body={"id": 1})
    await client.approve(REPO, 7, "abc")
    assert _api_requests(http)[0].json() == {"commit_id": "abc", "event": "APPROVE"}


async def test_merge_sends_sha_and_method(http: FakeHttp, client: GitHubClient) -> None:
    http.on("PUT", f"{BASE}/pulls/7/merge", body={"merged": True})
    assert await client.merge(REPO, 7, "abc", "squash") is True
    assert _api_requests(http)[0].json() == {"sha": "abc", "merge_method": "squash"}


@pytest.mark.parametrize("status", [405, 409])
async def test_merge_returns_false_on_405_and_409(
    http: FakeHttp, client: GitHubClient, status: int
) -> None:
    http.on("PUT", f"{BASE}/pulls/7/merge", status, {"message": "not mergeable"})
    assert await client.merge(REPO, 7, "abc", "squash") is False


async def test_add_label(http: FakeHttp, client: GitHubClient) -> None:
    http.on("POST", f"{BASE}/issues/7/labels", body=[])
    await client.add_label(REPO, 7, "major-ready")
    assert _api_requests(http)[0].json() == {"labels": ["major-ready"]}


async def test_remove_label_quotes_the_name(http: FakeHttp, client: GitHubClient) -> None:
    http.on("DELETE", f"{BASE}/issues/7/labels/update%20broken", body=[])
    await client.remove_label(REPO, 7, "update broken")
    assert _api_requests(http)[0].path.endswith("/labels/update%20broken")


async def test_remove_label_ignores_404(http: FakeHttp, client: GitHubClient) -> None:
    http.on(
        "DELETE", f"{BASE}/issues/7/labels/major-ready", 404, {"message": "Label does not exist"}
    )
    await client.remove_label(REPO, 7, "major-ready")


async def test_update_branch_sends_the_expected_head(http: FakeHttp, client: GitHubClient) -> None:
    http.on(
        "PUT", f"{BASE}/pulls/7/update-branch", 202, {"message": "Updating pull request branch."}
    )
    assert await client.update_branch(REPO, 7, "abc") is BranchUpdate.UPDATED
    assert _api_requests(http)[0].json() == {"expected_head_sha": "abc"}


async def test_update_branch_returns_false_on_422(http: FakeHttp, client: GitHubClient) -> None:
    http.on(
        "PUT", f"{BASE}/pulls/7/update-branch", 422, {"message": "expected head sha didn't match"}
    )
    assert await client.update_branch(REPO, 7, "abc") is BranchUpdate.NOT_NOW


async def test_unexpected_status_raises_github_error_without_token_in_message(
    http: FakeHttp, client: GitHubClient
) -> None:
    http.on("GET", f"{BASE}/compare/main...abc", 500, {"message": "boom"})
    with pytest.raises(GitHubError) as raised:
        await client.behind_by(REPO, "main", "abc")
    assert raised.value.status == 500
    assert raised.value.path == f"{BASE}/compare/main...abc"
    assert "ghs_x" not in str(raised.value)


async def test_failed_token_exchange_raises_github_error(rsa_key: RSAPrivateKey) -> None:
    http = FakeHttp()
    http.on("POST", "/app/installations/42/access_tokens", 401, {"message": "Bad credentials"})
    tokens = InstallationTokens(http, "123", CryptographySigner(rsa_key), lambda: 0.0)
    client = GitHubClient(GitHubApi(http, tokens, 42))
    with pytest.raises(GitHubError) as raised:
        await client.behind_by(REPO, "main", "abc")
    assert raised.value.status == 401


async def test_open_dependabot_prs_keeps_only_dependabots(
    http: FakeHttp, client: GitHubClient
) -> None:
    http.on(
        "GET",
        f"{BASE}/pulls",
        body=[
            {"number": 5, "user": {"login": "dependabot[bot]"}},
            {"number": 6, "user": {"login": "Isma-L154"}},
            {"number": 7, "user": {"login": "dependabot[bot]"}},
        ],
    )
    assert await client.open_dependabot_prs(REPO) == [5, 7]


async def test_update_branch_reports_403_as_forbidden(http: FakeHttp, client: GitHubClient) -> None:
    http.on("PUT", f"{BASE}/pulls/7/update-branch", 403, {"message": "Resource not accessible"})
    assert await client.update_branch(REPO, 7, "abc") is BranchUpdate.FORBIDDEN


async def test_installed_repositories(http: FakeHttp, client: GitHubClient) -> None:
    http.on(
        "GET",
        "/installation/repositories",
        body={
            "total_count": 2,
            "repositories": [
                {"name": "a", "owner": {"login": "o"}, "archived": False, "topics": ["x"]},
                {"name": "b", "owner": {"login": "o"}, "archived": True},
            ],
        },
    )
    assert await client.installed_repositories() == [
        InstalledRepo(RepoRef("o", "a"), archived=False, topics=("x",)),
        InstalledRepo(RepoRef("o", "b"), archived=True, topics=()),
    ]


async def test_branch_activity_lists_who_pushed_newest_first(
    http: FakeHttp, client: GitHubClient
) -> None:
    http.on(
        "GET",
        f"{BASE}/activity",
        body=[
            {
                "activity_type": "branch_deletion",
                "actor": {"login": "dependabot[bot]"},
                "after": "0",
            },
            {"activity_type": "push", "actor": {"login": "app-steward[bot]"}, "after": "bbb"},
            {"activity_type": "force_push", "actor": None, "after": "aab"},
            {
                "activity_type": "branch_creation",
                "actor": {"login": "dependabot[bot]"},
                "after": "aaa",
            },
        ],
    )
    activity = await client.branch_activity(REPO, "dependabot/npm/left-pad-2")
    assert activity == BranchActivity(
        (
            BranchPush("app-steward[bot]", "bbb", replaces_branch=False),
            BranchPush(None, "aab", replaces_branch=True),
            BranchPush("dependabot[bot]", "aaa", replaces_branch=True),
        ),
        complete=True,
    )
    query = http.requests[-1].query.split("&")
    assert "ref=refs%2Fheads%2Fdependabot%2Fnpm%2Fleft-pad-2" in query
    assert "per_page=100" in query


async def test_a_full_page_of_activity_may_be_truncated(
    http: FakeHttp, client: GitHubClient
) -> None:
    item = {"activity_type": "push", "actor": {"login": "dependabot[bot]"}, "after": "a"}
    http.on("GET", f"{BASE}/activity", body=[item] * 100)
    assert not (await client.branch_activity(REPO, "x")).complete
