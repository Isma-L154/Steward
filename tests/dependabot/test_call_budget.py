import itertools
import json
from collections import Counter
from collections.abc import Callable, Mapping
from typing import Any

import pytest

from steward.dependabot.decision import MANAGED_LABELS
from steward.dependabot.reevaluation import Reevaluation
from steward.dependabot.service import DependabotService
from steward.github.api import GitHubApi
from steward.github.app_auth import InstallationTokens
from steward.github.client import GitHubClient
from steward.github.http import HttpResponse
from steward.github.models import RepoRef
from tests.dependabot.fakes import REPO, STEWARD, FakeMemory, FakeTurns, minor_commit, no_sleep

OPEN = [9, 8, 7]
LIMIT = 50  # Workers Free: subrequests per invocation
RULE = {
    "type": "required_status_checks",
    "parameters": {"required_status_checks": [{"context": "test"}]},
}


class GitHubDouble:
    """Answers like GitHub, over HTTP, with `mergeable` unknown until the last re-read."""

    def __init__(
        self,
        labels: frozenset[str],
        behind: int,
        conclusion: str,
        update: int,
        status: str = "completed",
    ) -> None:
        self.calls = 0
        self.merged = 0
        self._labels = labels
        commit = minor_commit()
        listed = {"author": {"login": commit.author}, "commit": {"message": commit.message}}
        suite = {"id": 1, "status": "completed", "conclusion": conclusion}
        run = {"name": "test", "status": status, "conclusion": conclusion, "check_suite": suite}
        bot = {"login": "dependabot[bot]"}
        created = {"actor": bot, "after": "abc", "activity_type": "branch_creation"}
        token = {"token": "t", "expires_at": "2099-01-01T00:00:00Z"}
        self._answers: list[tuple[Callable[[str, str], bool], tuple[int, Any]]] = [
            (lambda _, path: path.endswith("/access_tokens"), (201, token)),
            (lambda _, path: path == "/pulls", (200, [{"number": n, "user": bot} for n in OPEN])),
            (lambda _, path: path.endswith("/update-branch"), (update, {})),
            (lambda _, path: path.endswith("/commits"), (200, [listed])),
            (lambda _, path: path == "/activity", (200, [created])),
            (lambda _, path: path.startswith("/rules/branches/"), (200, [RULE])),
            (lambda _, path: path.endswith("/required_status_checks"), (404, {})),
            (lambda _, path: path.endswith("/check-runs"), (200, {"check_runs": [run]})),
            (lambda _, path: path.endswith("/check-suites"), (200, {"check_suites": [suite]})),
            (lambda _, path: path.endswith("/status"), (200, {"statuses": []})),
            (lambda _, path: path.startswith("/compare/"), (200, {"behind_by": behind})),
        ]
        self._reads: Counter[str] = Counter()

    async def request(
        self, method: str, url: str, headers: Mapping[str, str], body: str | None = None
    ) -> HttpResponse:
        self.calls += 1
        path = url.removeprefix("https://api.github.com").split("?")[0]
        status, answer = self._answer(method, path.removeprefix(f"/repos/{REPO.full_name}"))
        return HttpResponse(status, json.dumps(answer))

    def _answer(self, method: str, path: str) -> tuple[int, Any]:
        if method == "PUT" and path.endswith("/merge"):
            self.merged += 1
        for matches, answer in self._answers:
            if matches(method, path):
                return answer
        if method == "GET" and path.startswith("/pulls/"):
            return 200, self._pull_request(path)
        return 200, {}

    def _pull_request(self, path: str) -> dict[str, Any]:
        self._reads[path] += 1
        return {
            "number": int(path.rsplit("/", maxsplit=1)[1]),
            "state": "open",
            "draft": False,
            "user": {"login": "dependabot[bot]"},
            "head": {"sha": "abc", "ref": "dependabot/uv/httpx-0.28.1"},
            "base": {"ref": "development"},
            "mergeable": None if self._reads[path] <= 3 else True,
            "labels": [{"name": label} for label in self._labels],
        }


class _Signer:
    async def sign(self, data: bytes) -> bytes:
        return b"signature"


LABELS = [
    frozenset(chosen)
    for size in range(len(MANAGED_LABELS) + 1)
    for chosen in itertools.combinations(sorted(MANAGED_LABELS), size)
]
SITUATIONS = [(0, "success", 202), (1, "success", 202), (1, "success", 403), (0, "failure", 202)]


async def _alarm(github: GitHubDouble) -> None:
    """One run of the alarm after a push: it lists the open updates and evaluates one."""
    tokens = InstallationTokens(github, "1", _Signer(), lambda: 0.0)
    client = GitHubClient(GitHubApi(github, tokens, 42))
    service = DependabotService(client, FakeMemory(), no_sleep, STEWARD)

    async def attempt(repo: RepoRef, number: int) -> bool:
        return (await service.attempt(repo, number)).moved

    await Reevaluation(client, attempt, FakeTurns()).step(REPO, pushed=True)


@pytest.mark.parametrize("labels", LABELS, ids=lambda labels: "+".join(sorted(labels)) or "none")
@pytest.mark.parametrize("status", ["completed", "in_progress"])
@pytest.mark.parametrize(("behind", "conclusion", "update"), SITUATIONS)
async def test_an_alarm_never_passes_the_subrequest_limit(
    labels: frozenset[str], behind: int, conclusion: str, update: int, status: str
) -> None:
    github = GitHubDouble(labels, behind, conclusion, update, status)
    await _alarm(github)
    bot_login = 1  # read by the Durable Object, once per instance
    assert github.calls + bot_login <= LIMIT


async def test_the_worst_case_of_an_alarm() -> None:
    github = GitHubDouble(MANAGED_LABELS, 0, "success", 202, status="in_progress")
    await _alarm(github)
    assert github.merged == 1
    # Token, list, one update at 20 calls: an alarm never evaluates a second one.
    assert github.calls == 1 + 1 + 20


async def test_only_a_check_left_running_costs_the_extra_call() -> None:
    github = GitHubDouble(MANAGED_LABELS, 0, "success", 202)
    await _alarm(github)
    assert github.calls == 1 + 1 + 19
