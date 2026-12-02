<p align="center">
  <img alt="Steward — Dependabot, handled" src="docs/brand/banner.png" width="880" />
</p>

<p align="center">
  <a href="https://github.com/Isma-L154/Steward/actions/workflows/ci.yml"><img alt="CI" src="https://github.com/Isma-L154/Steward/actions/workflows/ci.yml/badge.svg" /></a>
  <a href="https://github.com/Isma-L154/Steward/actions/workflows/deploy.yml"><img alt="Deploy" src="https://github.com/Isma-L154/Steward/actions/workflows/deploy.yml/badge.svg" /></a>
  <img alt="Python" src="https://img.shields.io/badge/Python-3.14-15803d?logo=python&logoColor=white" />
  <img alt="Cloudflare Workers" src="https://img.shields.io/badge/Cloudflare-Workers-15803d?logo=cloudflare&logoColor=white" />
  <a href="LICENSE"><img alt="License" src="https://img.shields.io/badge/license-MIT-15803d" /></a>
</p>

<p align="center">
  <b>A GitHub App that clears Dependabot pull requests across all your repositories.</b><br>
  Patch and minor updates merge once CI passes; majors wait for you, labelled by their CI result.
</p>

<p align="center">
  <a href="https://github.com/Isma-L154/Steward/issues">Report a bug</a> ·
  <a href="#running-locally">Run it locally</a>
</p>

---

## What it does

- **Merges safe updates by itself** — a Dependabot patch or minor update is approved and merged as soon as every check on it passes, using the first merge method both the repository and the rules of its base branch allow (squash first).
- **Never merges a major** — a major update gets `major-ready` when CI passes or `major-broken` when it fails, and waits for you.
- **Flags broken updates** — a patch or minor update with failing CI gets `update-broken`, and one whose branch GitHub will not let Steward update, or that anyone but Dependabot or Steward pushed to since Dependabot's latest force-push or branch creation, gets `update-blocked` and is never approved; both go away once it merges, and `update-broken` also when Steward updates the branch of an update whose checks are green again. One whose checks are not failing but that conflicts after Steward updated its branch gets `update-blocked` too, because Dependabot then leaves it alone: comment `@dependabot recreate` and Steward judges the new branch again.
- **One update at a time per repository** — evaluations for a repository run one after another, and an update behind its base branch (`main`, or the `target-branch` Dependabot is set to) gets its branch updated with it (once per head commit), so CI runs on the real combination before it merges.
- **Fails closed** — no auto-merge into a branch that has no required status checks of its own, when a required check never reported, when the update type is unclear, or when anyone but Dependabot (or Steward's own branch update) pushed a commit to the branch since Dependabot's latest force-push or branch creation.
- **Checks every repository against one set of rules** — on every push to the default branch and every Monday, it checks CI triggers, pinned actions, workflow permissions and concurrency, Dependabot coverage, required checks, direct pushes, commit identity, the README standard and the security baseline in `AGENTS.md` or `SECURITY.md`.
- **One issue per repository, never noise** — what fails is listed in a single "Repository standards" issue, updated in place, reopened if something breaks again and closed when everything passes. Closing it yourself dismisses the findings it lists: Steward never reopens it, and only a new finding opens a new issue.
- **Feeds the hub** — the hub (`hub.cloudils.com`) reads each repository's CI, latest deploy, open pull requests, issues, security alerts and standards state, plus the Dependabot work that waits for you, through a service binding only; nothing of it is public. The contract is [`docs/hub-api.md`](docs/hub-api.md).
- **Leaves alone what you exclude** — archived repositories and any repository with the `steward-ignore` topic are skipped by everything Steward does.
- **Acts only on accounts you allow** — the owner's account and the ones in `ALLOWED_ACCOUNTS`. If any other account installs the App, Steward uninstalls itself from it, and it never uninstalls the App's own account.

The design is in [`docs/superpowers/specs/2026-10-18-steward-design.md`](docs/superpowers/specs/2026-10-18-steward-design.md).

## How it works

```mermaid
flowchart LR
    GH["🐙 GitHub"] -- "workflow_run / push webhooks" --> W["⚙️ Steward Worker<br/>/webhook"]
    C["⏰ Cron<br/>Mondays 06:00 UTC"] --> W
    W -- "Dependabot PRs, one per repository" --> Q["🔒 MergeQueue<br/>Durable Object"]
    W -- "audits, one per repository" --> A["📋 StandardsAudit<br/>Durable Object"]
    Q -- "App JWT → installation token" --> API["🔌 GitHub REST + GraphQL"]
    A --> API
    Q --> S[("🗄️ Durable Object storage<br/>branch updates")]
    H["🧭 Hub Worker"] -- "service binding<br/>props caller=hub" --> HA["🚪 HubApi<br/>/v1/health · /v1/report"]
    HA --> HD["📊 HubData<br/>Durable Object"]
    HD -- "read-only installation token" --> API
    HD --> S2[("🗄️ Durable Object storage<br/>health and report cache")]
```

GitHub sends a `workflow_run` webhook when a CI run finishes. The Worker verifies its signature, keeps only pull requests on `dependabot/` branches, and hands each one to the `MergeQueue` Durable Object for its repository. That object holds a lock, so two updates are never merged onto the same branch without CI running in between. A push to the default branch, or to `development`, `develop` or `dev`, wakes the open updates, whatever their base: they may have fallen behind with no CI run left to do it. The object answers at once and evaluates them from its alarm, one per run and in turns, until two of them have moved or ten have been evaluated; the next push goes on from there.

The queue reads the pull request, its commits, the required checks (rulesets and classic branch protection) and every check run and commit status, then a pure decision table (`src/steward/dependabot/decision.py`) says what to do. The update type comes from the metadata block Dependabot writes into its commit message; anything missing or unknown counts as major.

For the rules, a push to a repository's default branch (or the weekly cron, which lists every installed repository) asks the `StandardsAudit` Durable Object for that repository. One GraphQL query plus three REST calls build a snapshot (workflows, Dependabot config, README, `AGENTS.md`, `SECURITY.md`, the file tree, required checks, the last 30 days of commits and merged pull requests); pure checks in `src/steward/standards/` turn it into findings. One audit per Durable Object call keeps each audit inside the free plan's 50 subrequests per invocation, and the object runs one repository's audits one at a time, so overlapping pushes never open two issues.

The hub calls the `HubApi` entrypoint, which the public domain never reaches, and it forwards to the single `HubData` Durable Object. That object reads every managed repository in one GraphQL query with an installation token narrowed to read permissions. It keeps the result, health and report alike, for 5 minutes, with one refresh at a time however many calls arrive. Anything GitHub does not state plainly reads `unknown`.

The App JWT is signed with the runtime's native WebCrypto, not with a Python RSA library: RSA compiled to WebAssembly costs more CPU time than a request may use. GitHub's PKCS#1 key is wrapped as PKCS#8 for it (`src/steward/github/keys.py`), and the main Worker never touches the key; only the Durable Objects sign, about once an hour each.

**Stack:** Python 3.14 · Cloudflare Python Workers · Durable Objects · Cron Triggers · WebCrypto · `pydantic` · PyYAML · uv + pywrangler

## Running locally

Needs Python 3.14, [uv](https://docs.astral.sh/uv/) and Node.js 24.

```bash
npm ci                                  # wrangler
uv sync                                 # Python dependencies
uv run pytest                           # unit tests, offline
uv run ruff check . && uv run ruff format --check .
uv run mypy src tests

cp .dev.vars.example .dev.vars          # fill in the values below
uv run pywrangler dev --test-scheduled  # http://localhost:8787/health; the integration tests expect ALLOWED_ACCOUNTS=Wal-014 in .dev.vars
npx wrangler dev -c tests/integration/caller/wrangler.toml  # stand-in hub on :8788, bound to HubApi
uv run pytest -m integration            # against both running dev servers
```

| Variable | Description |
| -------- | ----------- |
| `APP_ID` | The GitHub App's ID, from its settings page. |
| `PRIVATE_KEY` | The App's private key (PEM), generated on its settings page. Locally any RSA key works: `openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048`. |
| `WEBHOOK_SECRET` | The webhook secret set on the App. The integration tests sign with `STEWARD_WEBHOOK_SECRET` (default `ci-webhook-secret`). |

> ⚠️ `.dev.vars` is git-ignored and must never be committed.

`OWNER_EMAIL` (the email the owner's commits must carry), `OWNER_LOGIN` (the owner's account) and `ALLOWED_ACCOUNTS` (other accounts Steward may merge for, comma-separated; empty means the owner only) are plain variables in `wrangler.toml`. With `--test-scheduled`, `curl "http://localhost:8787/cdn-cgi/local/scheduled?cron=0+6+*+*+MON&format=json"` runs the weekly sweep once.

On Windows with the repository outside `C:`, Pyodide only sees the current drive: set `UV_CACHE_DIR` and `UV_PYTHON_INSTALL_DIR` to folders on the repository's drive before running `pywrangler`.

`uv run pywrangler deploy --dry-run --outdir .wrangler/dry-run` bundles the Worker without deploying, as CI does.

The banner is drawn in `docs/brand/banner.src.html`. Regenerate it with:

```bash
node docs/brand/build-banner.mjs
npx -y playwright@1.63.0 screenshot --viewport-size "1280,640" "file:///<absolute path>/docs/brand/banner.html" docs/brand/banner.png
```

## Deployment

Every push to `main` runs `deploy.yml`: the full CI, then `pywrangler deploy` with the commit as `BUILD_VERSION`, then a wait until `https://steward.cloudils.com/health` reports that version.

- Repository secret `CLOUDFLARE_API_TOKEN` (allowed to deploy Workers and their custom domain) and repository variable `CLOUDFLARE_ACCOUNT_ID`.
- Worker secrets `APP_ID`, `PRIVATE_KEY`, `WEBHOOK_SECRET`, set once with `uv run pywrangler secret put <NAME>`.

First-time setup of the GitHub App (Settings → Developer settings → GitHub Apps → New):

- Webhook URL `https://steward.cloudils.com/webhook` and a generated secret.
- Repository permissions: Metadata read, Contents read and write, Pull requests read and write, Issues read and write, Checks read, Commit statuses read, Actions read, Administration read, Deployments read, Dependabot alerts read (the last two for the hub; without them the hub API answers 502).
- Events: Workflow run and Push. Installable only on this account.
- Private key: **Credentials → Key pairs** on the App's settings page; the downloaded `.pem` goes into the `PRIVATE_KEY` Worker secret (`uv run pywrangler secret put PRIVATE_KEY < <file>.pem`).
- Install it on the repositories it should look after; it acts only where it is installed.

## Security

- **Secrets:** the App key, ID and webhook secret are Worker secrets only; any missing or unparseable one makes every route, `/health` included, answer 500.
- **Webhook authentication:** `X-Hub-Signature-256` is checked with HMAC-SHA256 and a constant-time comparison over the raw body before anything is parsed; failures answer 401.
- **Input validation:** strict pydantic models for the fields used, no coercion; bodies over 1 MiB or without a declared length answer 413, malformed ones 400.
- **Rate limiting:** 120 webhook requests per minute per client IP; 60 hub API calls per minute, and GitHub is read for the hub at most once every 5 minutes.
- **Hub API:** reachable only through a service binding whose `props.caller` is `hub` (the public domain answers 404, checked after every deploy); `GET` on two exact paths only; responses carry a fixed field list, links built by Steward to `https://github.com/` only, and titles stripped of control characters.
- **Least privilege:** the hub API reads GitHub with a token limited to read permissions; installation tokens are short-lived and cached until five minutes before they expire; errors log the status and path, never a token or a payload.
- **Headers:** every response carries `Content-Security-Policy: default-src 'none'; frame-ancestors 'none'; base-uri 'none'`, HSTS, `nosniff`, `Referrer-Policy: no-referrer` and `Cache-Control: no-store`.
- CORS and Row Level Security do not apply: no browser calls this Worker and there is no multi-user data (see `AGENTS.md`).

## License

[MIT](LICENSE). Bricolage Grotesque and JetBrains Mono, used in the banner, are under the SIL Open Font License (`docs/brand/fonts/OFL-*.txt`).
