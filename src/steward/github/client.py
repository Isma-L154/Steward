from collections.abc import Mapping, Sequence
from http import HTTPStatus
from typing import Any
from urllib.parse import quote

from steward.github.api import GitHubApi
from steward.github.models import (
    DEPENDABOT_LOGIN,
    MERGE_METHODS,
    BranchActivity,
    BranchPush,
    BranchRules,
    BranchUpdate,
    CheckResult,
    CheckState,
    Commit,
    InstalledRepo,
    MergeMethod,
    PullRequest,
    RepoRef,
)

# A Dependabot pull request has far fewer than 100 commits or checks, so one page is enough.
_PAGE = "?per_page=100"
_ACTIVITY_PAGE = 100
_BRANCH_UPDATES = {
    HTTPStatus.ACCEPTED: BranchUpdate.UPDATED,
    HTTPStatus.UNPROCESSABLE_ENTITY: BranchUpdate.NOT_NOW,
    HTTPStatus.FORBIDDEN: BranchUpdate.FORBIDDEN,
}
_MERGE_SETTINGS: tuple[tuple[str, MergeMethod], ...] = (
    ("allow_squash_merge", "squash"),
    ("allow_merge_commit", "merge"),
    ("allow_rebase_merge", "rebase"),
)
_PASSING_CONCLUSIONS = frozenset({"success", "neutral", "skipped"})
_STATUS_STATES = {
    "success": CheckState.SUCCESS,
    "pending": CheckState.PENDING,
    "failure": CheckState.FAILURE,
    "error": CheckState.FAILURE,
}


def _left_running(run: dict[str, Any]) -> bool:
    """GitHub sometimes leaves a check that already has its result marked as running, for good."""
    return run["status"] == "in_progress" and run["conclusion"] is not None


def _passes(conclusion: str) -> bool:
    return conclusion in _PASSING_CONCLUSIONS


def _check_run_state(run: dict[str, Any], finished_suites: Mapping[int, str]) -> CheckState:
    if _left_running(run):
        # Its result counts only when its own suite finished the same way.
        suite_id = (run.get("check_suite") or {}).get("id")
        suite = finished_suites.get(suite_id) if isinstance(suite_id, int) else None
        passed = _passes(run["conclusion"])
        if suite is not None and _passes(suite) == passed:
            return CheckState.SUCCESS if passed else CheckState.FAILURE
        return CheckState.PENDING
    if run["status"] != "completed":
        return CheckState.PENDING
    return CheckState.SUCCESS if run["conclusion"] in _PASSING_CONCLUSIONS else CheckState.FAILURE


def _allowed_merge_methods(rules: Sequence[dict[str, Any]]) -> frozenset[MergeMethod]:
    allowed = MERGE_METHODS
    for rule in rules:
        if rule["type"] == "pull_request":
            methods = (rule.get("parameters") or {}).get("allowed_merge_methods")
            allowed &= MERGE_METHODS if methods is None else frozenset(methods)
        elif rule["type"] == "required_linear_history":
            allowed -= {"merge"}
    return allowed


class GitHubClient:
    def __init__(self, api: GitHubApi) -> None:
        self._api = api

    async def installed_repositories(self) -> list[InstalledRepo]:
        # One page: the account has far fewer than 100 repositories.
        data = await self._api.get("/installation/repositories?per_page=100")
        return [
            InstalledRepo(
                RepoRef(item["owner"]["login"], item["name"]),
                archived=bool(item.get("archived")),
                topics=tuple(item.get("topics") or ()),
            )
            for item in data["repositories"]
        ]

    async def pull_request(self, repo: RepoRef, number: int) -> PullRequest:
        data = await self._api.get(f"/repos/{repo.full_name}/pulls/{number}")
        return PullRequest(
            number=data["number"],
            state=data["state"],
            draft=data["draft"],
            author=data["user"]["login"],
            head_sha=data["head"]["sha"],
            head_ref=data["head"]["ref"],
            base_ref=data["base"]["ref"],
            mergeable=data["mergeable"],
            labels=frozenset(label["name"] for label in data["labels"]),
        )

    async def open_dependabot_prs(self, repo: RepoRef) -> list[int]:
        pulls = await self._api.get(f"/repos/{repo.full_name}/pulls?state=open&per_page=100")
        return [pull["number"] for pull in pulls if pull["user"]["login"] == DEPENDABOT_LOGIN]

    async def pull_request_commits(self, repo: RepoRef, number: int) -> list[Commit]:
        data = await self._api.get(f"/repos/{repo.full_name}/pulls/{number}/commits{_PAGE}")
        return [
            Commit(item["author"]["login"] if item["author"] else None, item["commit"]["message"])
            for item in data
        ]

    async def branch_activity(self, repo: RepoRef, branch: str) -> BranchActivity:
        ref = quote(f"refs/heads/{branch}", safe="")
        items = await self._api.get(
            f"/repos/{repo.full_name}/activity?ref={ref}&per_page={_ACTIVITY_PAGE}"
        )
        pushes = tuple(
            BranchPush(
                (item.get("actor") or {}).get("login"),
                item["after"],
                replaces_branch=item["activity_type"] in {"force_push", "branch_creation"},
            )
            for item in items
            if item["activity_type"] != "branch_deletion"
        )
        return BranchActivity(pushes, complete=len(items) < _ACTIVITY_PAGE)

    async def branch_rules(self, repo: RepoRef, branch: str) -> BranchRules:
        # Repositories may protect a branch with rulesets, classic protection, or both.
        rules = await self._api.get(f"/repos/{repo.full_name}/rules/branches/{quote(branch)}")
        names = {
            check["context"]
            for rule in rules
            if rule["type"] == "required_status_checks"
            for check in rule["parameters"]["required_status_checks"]
        }
        status, classic = await self._api.call(
            "GET",
            f"/repos/{repo.full_name}/branches/{quote(branch)}/protection/required_status_checks",
            accept=frozenset({HTTPStatus.OK, HTTPStatus.NOT_FOUND}),
        )
        if status == HTTPStatus.OK:
            names |= set(classic.get("contexts", []))
            names |= {check["context"] for check in classic.get("checks", [])}
        return BranchRules(frozenset(names), _allowed_merge_methods(rules))

    async def check_results(self, repo: RepoRef, sha: str) -> list[CheckResult]:
        runs = await self._api.get(f"/repos/{repo.full_name}/commits/{sha}/check-runs{_PAGE}")
        statuses = await self._api.get(f"/repos/{repo.full_name}/commits/{sha}/status{_PAGE}")
        reported = [
            CheckResult(status["context"], _STATUS_STATES.get(status["state"], CheckState.FAILURE))
            for status in statuses["statuses"]
        ]
        left = [run for run in runs["check_runs"] if _left_running(run)]
        others = [run for run in runs["check_runs"] if not _left_running(run)]
        finished: dict[int, str] = {}
        known = [_check_run_state(run, finished) for run in others] + [
            result.state for result in reported
        ]
        # Asked only when it can change the verdict: never once another check already failed, so a
        # failed call cannot hide a red check.
        if (
            left
            and CheckState.FAILURE not in known
            and (
                any(not _passes(run["conclusion"]) for run in left)
                or all(state is CheckState.SUCCESS for state in known)
            )
        ):
            finished = await self._finished_suites(repo, sha)
        return [
            CheckResult(run["name"], _check_run_state(run, finished)) for run in runs["check_runs"]
        ] + reported

    async def _finished_suites(self, repo: RepoRef, sha: str) -> dict[int, str]:
        data = await self._api.get(f"/repos/{repo.full_name}/commits/{sha}/check-suites{_PAGE}")
        return {
            suite["id"]: suite["conclusion"]
            for suite in data["check_suites"]
            if suite["status"] == "completed" and suite["conclusion"] is not None
        }

    async def behind_by(self, repo: RepoRef, base_ref: str, head_sha: str) -> int:
        data = await self._api.get(
            f"/repos/{repo.full_name}/compare/{quote(base_ref)}...{head_sha}"
        )
        return int(data["behind_by"])

    async def merge_methods(self, repo: RepoRef) -> list[MergeMethod]:
        """The methods the repository allows, the preferred one first."""
        data = await self._api.get(f"/repos/{repo.full_name}")
        return [method for setting, method in _MERGE_SETTINGS if data.get(setting, True)]

    async def approve(self, repo: RepoRef, number: int, sha: str) -> None:
        await self._api.call(
            "POST",
            f"/repos/{repo.full_name}/pulls/{number}/reviews",
            {"commit_id": sha, "event": "APPROVE"},
        )

    async def merge(self, repo: RepoRef, number: int, sha: str, method: MergeMethod) -> bool:
        # 405: not mergeable now; 409: the head moved since `sha`. Both mean "not this time".
        status, _ = await self._api.call(
            "PUT",
            f"/repos/{repo.full_name}/pulls/{number}/merge",
            {"sha": sha, "merge_method": method},
            accept=frozenset({HTTPStatus.OK, HTTPStatus.METHOD_NOT_ALLOWED, HTTPStatus.CONFLICT}),
        )
        return status == HTTPStatus.OK

    async def add_label(self, repo: RepoRef, number: int, label: str) -> None:
        await self._api.call(
            "POST", f"/repos/{repo.full_name}/issues/{number}/labels", {"labels": [label]}
        )

    async def remove_label(self, repo: RepoRef, number: int, label: str) -> None:
        await self._api.call(
            "DELETE",
            f"/repos/{repo.full_name}/issues/{number}/labels/{quote(label, safe='')}",
            accept=frozenset({HTTPStatus.OK, HTTPStatus.NOT_FOUND}),
        )

    async def update_branch(
        self, repo: RepoRef, number: int, expected_head_sha: str
    ) -> BranchUpdate:
        status, _ = await self._api.call(
            "PUT",
            f"/repos/{repo.full_name}/pulls/{number}/update-branch",
            {"expected_head_sha": expected_head_sha},
            accept=frozenset(_BRANCH_UPDATES),
        )
        return _BRANCH_UPDATES[HTTPStatus(status)]
