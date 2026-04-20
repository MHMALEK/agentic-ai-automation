from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # DB / queue
    database_url: str = "postgresql+asyncpg://agent:agentpass@db:5432/agentdb"
    redis_url: str = "redis://redis:6379"
    environment: str = "local"
    secret_key: str = "change-me"

    # Agent backend
    agent_backend: str = "aider"  # aider | opencode | custom

    # Branch/commit naming conventions
    branch_name_template: str = "{ticket_key}"
    commit_message_template: str = "{type}({ticket_key}): {summary}"

    # Git commit author (empty email falls back to JIRA_USER_EMAIL).
    git_committer_name: str = "Coding Agent"
    git_committer_email: str = ""

    # LLM
    llm_provider: str = "anthropic"  # anthropic | gemini
    anthropic_api_key: str = ""
    gemini_api_key: str = ""
    planner_model: str = "claude-sonnet-4-20250514"
    coder_model: str = "claude-sonnet-4-20250514"
    reviewer_model: str = "claude-haiku-4-5-20251001"
    max_agent_iterations: int = 20
    max_tokens_per_run: int = 100_000
    agent_timeout_seconds: int = 300
    run_cost_limit_usd: float = 2.0

    # Jira
    jira_base_url: str
    jira_user_email: str
    jira_api_token: str

    # VCS provider — picks which platform hosts the repo and receives the MR/PR
    vcs_provider: str = "gitlab"  # gitlab | github

    # GitLab (used when VCS_PROVIDER=gitlab)
    gitlab_url: str = "https://gitlab.com"
    gitlab_token: str = ""
    gitlab_project_id: int = 0
    gitlab_default_branch: str = "main"

    # GitHub (used when VCS_PROVIDER=github)
    github_api_url: str = "https://api.github.com"
    github_token: str = ""
    github_repo: str = ""  # owner/repo, e.g. "MHMALEK/agentic-ai-automation"
    github_default_branch: str = "main"

    # Repo to clone (shared between providers)
    repo_ssh_url: str = ""
    repo_https_url: str = ""

    # Slack
    slack_webhook_url: str = ""
    slack_alert_channel: str = "#agent-alerts"
    slack_info_channel: str = "#agent-runs"

    # Logging
    log_level: str = "INFO"


settings = Settings()
