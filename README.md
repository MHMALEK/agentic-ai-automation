# Agentic AI Automation

Jira ticket → coding agent → GitLab MR or GitHub PR, end-to-end in a local Docker Compose stack.

Submit a ticket key, the orchestrator clones the repo, runs a pluggable coding agent (Aider, OpenCode, or a custom built-in agent), reviews the diff, and opens a merge/pull request on the VCS provider of your choice — all from one command.

## Stack

| Service | Port | Purpose |
|---|---|---|
| `orchestrator` | 8000 | FastAPI — accepts Jira tickets, manages run lifecycle |
| `worker` | — | Coding agent loop (polls Redis, runs LLM, pushes branch) |
| `db` | 5432 | Postgres — run state, model call log, events |
| `redis` | 6379 | Task queue (FIFO list) |
| `adminer` | 8080 | DB GUI (optional) |

## Quickstart

### 1. Prerequisites

- Docker + Docker Compose
- A Jira project with API token
- A GitLab project (with project-scoped `api` + `write_repository` token) **or** a GitHub repo (with a token that has Contents + Pull Requests write access)
- An LLM API key (Anthropic or Gemini)

### 2. Configure

```bash
cp .env.example .env
# Edit .env — fill in all the required values
```

Required `.env` values:
- `AGENT_BACKEND` (`aider` recommended, `opencode`, or `custom`)
- `LLM_PROVIDER` (`anthropic` or `gemini`) + the matching API key
- `JIRA_BASE_URL`, `JIRA_USER_EMAIL`, `JIRA_API_TOKEN`
- `VCS_PROVIDER` (`gitlab` or `github`)
- If GitLab: `GITLAB_TOKEN` (optional: `GITLAB_PROJECT_ID` — auto-resolved from repo URL if omitted)
- If GitHub: `GITHUB_TOKEN`, `GITHUB_REPO` (as `owner/repo`)
- `REPO_HTTPS_URL` or `REPO_SSH_URL` — see `.env.example` for per-provider examples

### Agent backend

The worker can run one of three coding agents, switched via `AGENT_BACKEND`:

- `aider` — uses [Aider](https://aider.chat) as a subprocess. Aider handles repo map, file selection, edits, diffs, and commits. Recommended default.
- `opencode` — uses [OpenCode](https://opencode.ai) as a subprocess. LSP-aware, supports 75+ providers. The wrapper stages and commits changes after OpenCode finishes.
- `custom` — uses the in-house planner + coder loop in `orchestrator/app/agent/coding_agent.py`. Useful for learning how a coding agent works end-to-end.

All backends share the same LLM provider settings (`LLM_PROVIDER`, model names, API keys). Model names are auto-prefixed to each tool's convention:

- Aider / LiteLLM: `gemini-2.5-flash` becomes `gemini/gemini-2.5-flash`
- OpenCode / Models.dev: `gemini-2.5-flash` becomes `google/gemini-2.5-flash`

To switch:

```bash
# In .env
AGENT_BACKEND=aider   # or: opencode | custom

# Then recreate the worker
docker compose up -d --force-recreate worker
```

### VCS provider

Switch where the merge/pull request is opened via `VCS_PROVIDER`:

- `gitlab` — uses `GITLAB_TOKEN` and the repo URL in `REPO_HTTPS_URL`/`REPO_SSH_URL`. Project ID is auto-resolved from the URL if `GITLAB_PROJECT_ID` is unset.
- `github` — uses `GITHUB_TOKEN` and `GITHUB_REPO` (`owner/repo`). The PR is opened against `GITHUB_DEFAULT_BRANCH`.

The clone/push path uses plain `git` over HTTPS or SSH and works for both providers. Only the MR/PR API layer differs.

Example GitHub setup:

```bash
VCS_PROVIDER=github
GITHUB_TOKEN=ghp_...
GITHUB_REPO=yourname/yourrepo
REPO_HTTPS_URL=https://${GITHUB_TOKEN}@github.com/yourname/yourrepo.git
```

### 3. Start

```bash
./scripts/setup.sh   # first time only
./scripts/dev.sh     # starts all services with live logs
```

### 4. Fire a test run

```bash
# In a second terminal
./scripts/test_run.sh ENG-123
```

This will:
1. POST to `/runs` with your ticket key
2. Poll status every 3s and print it
3. Print the MR URL and cost on success, or error + retry command on failure

### 5. Inspect the DB

```bash
./scripts/db.sh runs            # list recent runs
./scripts/db.sh events <run_id> # events for a specific run
./scripts/db.sh costs           # token cost breakdown by model
./scripts/db.sh reset           # wipe all runs (dev only)
```

### 6. Adminer (DB GUI)

Open http://localhost:8080
- System: PostgreSQL
- Server: db
- Username: agent
- Password: agentpass
- Database: agentdb

## API

```bash
# Submit a run
curl -X POST http://localhost:8000/runs \
  -H "Content-Type: application/json" \
  -d '{"ticket_key": "ENG-123"}'

# Get run status
curl http://localhost:8000/runs/<run_id>

# Get run events (timeline)
curl http://localhost:8000/runs/<run_id>/events

# Retry a failed run
curl -X POST http://localhost:8000/runs/<run_id>/retry

# Health check
curl http://localhost:8000/health
```

## Run statuses

```
pending → cloning → planning → coding → opening_mr → reviewing → succeeded
                                                                ↘ failed
```

## Notifications

Set `SLACK_WEBHOOK_URL` in `.env` to get Slack messages for:
- `run.started` — when the agent begins
- `run.succeeded` — with MR link and cost
- `run.failed` — with error and a one-click retry button
- `review.blocked` — when the reviewer flags critical issues

Leave it blank to disable (notifications are silently skipped).

## Cost controls

Set in `.env`:
- `RUN_COST_LIMIT_USD=2.0` — abort a run if it exceeds this
- `MAX_TOKENS_PER_RUN=100000` — abort if total tokens exceed this
- `MAX_AGENT_ITERATIONS=20` — max coder turns before giving up

## Troubleshooting

**Worker can't clone the repo**
Make sure `REPO_HTTPS_URL` includes the token: `https://oauth2:TOKEN@gitlab.com/...`

**Jira 401 errors**
Your `JIRA_API_TOKEN` should be a Jira API token (not your password). Generate one at https://id.atlassian.com/manage-profile/security/api-tokens

**GitLab 403 on MR creation**
The token needs `api` scope, not just `read_repository`. Check the token permissions in GitLab → Settings → Access Tokens.

**Agent loop not finishing**
Check worker logs: `docker-compose logs -f worker`. Increase `MAX_AGENT_ITERATIONS` or `MAX_TOKENS_PER_RUN` if the task is complex.

## Project structure

```
jira-agent/
├── docker-compose.yml
├── .env.example
├── .gitignore
├── scripts/
│   ├── setup.sh         # first-time setup
│   ├── dev.sh           # start stack
│   ├── test_run.sh      # fire a run + poll
│   └── db.sh            # DB shortcuts
├── infra/
│   └── postgres/
│       └── init.sql     # schema
└── orchestrator/
    ├── Dockerfile
    ├── requirements.txt
    └── app/
        ├── main.py          # FastAPI app
        ├── config.py        # settings (pydantic-settings)
        ├── worker.py        # worker polling loop
        ├── api/
        │   ├── runs.py      # POST /runs, GET /runs/:id, POST /runs/:id/retry
        │   └── health.py
        ├── agent/
        │   ├── coding_agent.py   # planner + coder loop + tools
        │   └── reviewer.py       # diff reviewer
        ├── db/
        │   ├── models.py    # SQLAlchemy ORM
        │   └── session.py   # async engine
        └── services/
            ├── jira.py          # Jira REST API
            ├── gitlab.py        # GitLab API (MR creation, comments)
            ├── queue.py         # Redis push/pop
            └── notifications.py # Slack webhooks
```
