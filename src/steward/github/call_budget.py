from collections.abc import Mapping

from steward.github.http import HttpClient, HttpResponse

# The free plan's 50 subrequests, minus the two calls made outside the budget: the installation
# token and the bot's login.
CALLS_PER_INVOCATION = 48


class CallBudget:
    """HttpClient that counts the GitHub calls one invocation makes."""

    def __init__(self, http: HttpClient) -> None:
        self._http = http
        self._left = CALLS_PER_INVOCATION

    def left(self) -> int:
        return self._left

    async def request(
        self, method: str, url: str, headers: Mapping[str, str], body: str | None = None
    ) -> HttpResponse:
        self._left -= 1
        return await self._http.request(method, url, headers, body)
