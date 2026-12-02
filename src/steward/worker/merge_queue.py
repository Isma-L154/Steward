import asyncio
import json
import time
from http import HTTPStatus
from typing import Any
from urllib.parse import urlparse

from workers import DurableObject, Response

from steward.config import Config, MissingConfig, load_config
from steward.dependabot.reevaluation import Reevaluation, setup_retry_delay_ms
from steward.dependabot.service import DependabotService
from steward.github.api import GitHubApi
from steward.github.app_auth import InstallationTokens, bot_login
from steward.github.client import GitHubClient
from steward.github.http import GitHubError
from steward.github.models import RepoRef
from steward.worker.branch_update_memory import DurableObjectBranchUpdateMemory
from steward.worker.fetch_http import WorkersFetch
from steward.worker.responses import error_response, json_response
from steward.worker.turn_storage import DurableObjectTurns
from steward.worker.webcrypto import WebCryptoSigner

# What a push leaves for the alarm. The job stays: the alarm may run many times for one push.
_JOB = "reevaluation:job"
# A counter, so a push that arrives while the alarm runs is never taken for the one it handled.
_PUSHED = "reevaluation:pushed"
_RETRIES = "reevaluation:retries"


def _now_ms() -> int:
    return int(time.time() * 1000)


class MergeQueue(DurableObject):
    """One instance per repository: evaluations run one at a time, so two Dependabot updates
    can never be merged onto the same `main` without CI running between them."""

    def __init__(self, ctx: Any, env: Any) -> None:
        super().__init__(ctx, env)
        # An alarm does not keep requests out, so it takes the lock too.
        self._lock = asyncio.Lock()
        self._http = WorkersFetch()
        self._tokens: InstallationTokens | None = None
        self._own_login: str | None = None

    async def fetch(self, request: Any) -> Response:
        path = urlparse(request.url).path
        if path not in {"/evaluate", "/evaluate-open"} or request.method != "POST":
            return error_response("not_found", HTTPStatus.NOT_FOUND)
        try:
            config = load_config(self.env)
        except MissingConfig as error:
            print(f"configuration error: {error}")
            return error_response("misconfigured", HTTPStatus.INTERNAL_SERVER_ERROR)
        job = json.loads(await request.text())
        repo = RepoRef(job["owner"], job["name"])
        # The webhook already filters accounts; a job from anywhere else must not merge either.
        if not config.accounts.may_act(repo.owner):
            print(f"{repo.full_name}: account not allowed")
            return error_response("forbidden", HTTPStatus.FORBIDDEN)
        if path == "/evaluate-open":
            await self.ctx.storage.put(_JOB, json.dumps(job))
            pushes = int(await self.ctx.storage.get(_PUSHED) or 0)
            await self.ctx.storage.put(_PUSHED, pushes + 1)
            await self.ctx.storage.setAlarm(_now_ms())
            return json_response({"status": "scheduled"}, HTTPStatus.ACCEPTED)
        try:
            async with self._lock:
                service, _ = await self._service(config, job["installation_id"])
                decision = await service.evaluate(repo, job["number"])
        except GitHubError as error:
            print(f"{repo.full_name}#{job['number']}: {error}")
            return error_response("github_error", HTTPStatus.BAD_GATEWAY)
        print(f"{repo.full_name}#{job['number']}: {decision.kind} {decision.label or ''}")
        return json_response({"decision": decision.kind.value}, HTTPStatus.OK)

    async def alarm(self, alarm_info: Any = None) -> None:
        """One open update per run: each run has its own 50 subrequests, so none is cut between
        approving and merging."""
        stored = await self.ctx.storage.get(_JOB)
        if stored is None:
            return
        job = json.loads(stored)
        repo = RepoRef(job["owner"], job["name"])
        try:
            config = load_config(self.env)
        except MissingConfig as error:
            print(f"configuration error: {error}")
            return
        # It may have stopped being allowed since the push.
        if not config.accounts.may_act(repo.owner):
            print(f"{repo.full_name}: account not allowed")
            return
        async with self._lock:
            pushes = await self.ctx.storage.get(_PUSHED)
            try:
                service, client = await self._service(config, job["installation_id"])

                async def attempt(repo: RepoRef, number: int) -> bool:
                    result = await service.attempt(repo, number)
                    label = result.decision.label or ""
                    print(f"{repo.full_name}#{number}: {result.decision.kind} {label} (push)")
                    return result.moved

                turns = DurableObjectTurns(self.ctx.storage)
                goes_on = await Reevaluation(client, attempt, turns).step(repo, bool(pushes))
            except Exception as error:
                # Uncaught it would restart the object and drop the evaluations waiting for the
                # lock, so the alarm retries by itself.
                print(f"{repo.full_name}#open: {error!r}")
                await self._retry_later(pushes)
                return
            if pushes and await self.ctx.storage.get(_PUSHED) == pushes:
                await self.ctx.storage.delete(_PUSHED)
            await self.ctx.storage.delete(_RETRIES)
            if goes_on:
                await self.ctx.storage.setAlarm(_now_ms())

    async def _retry_later(self, pushes: Any) -> None:
        retries = int(await self.ctx.storage.get(_RETRIES) or 0)
        delay = setup_retry_delay_ms(retries)
        if delay is None:
            # Given up: the next push lists the open updates again.
            if pushes and await self.ctx.storage.get(_PUSHED) == pushes:
                await self.ctx.storage.delete(_PUSHED)
            await self.ctx.storage.delete(_RETRIES)
            return
        await self.ctx.storage.put(_RETRIES, retries + 1)
        await self.ctx.storage.setAlarm(_now_ms() + delay)

    async def _service(
        self, config: Config, installation_id: int
    ) -> tuple[DependabotService, GitHubClient]:
        signer = WebCryptoSigner(config.private_key_pkcs8)
        if self._tokens is None:
            self._tokens = InstallationTokens(self._http, config.app_id, signer, time.time)
        if self._own_login is None:
            self._own_login = await bot_login(self._http, config.app_id, signer, int(time.time()))
        client = GitHubClient(GitHubApi(self._http, self._tokens, installation_id))
        memory = DurableObjectBranchUpdateMemory(self.ctx.storage)
        return DependabotService(client, memory, asyncio.sleep, self._own_login), client
