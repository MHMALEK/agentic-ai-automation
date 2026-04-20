"""
GitHub integration: open PR, post review comment.

Branch push is handled generically by the worker via the git CLI; this module
only handles platform-specific API operations.
"""
import re
from urllib.parse import urlparse

import httpx
import structlog

from app.config import settings

log = structlog.get_logger()


def _infer_repo_from_url() -> str | None:
    """Extract 'owner/repo' from REPO_HTTPS_URL or REPO_SSH_URL if it's a github URL."""
    for url in (settings.repo_https_url, settings.repo_ssh_url):
        if not url:
            continue
        m = re.match(r"^[\w.-]+@github\.com:(.+?)(?:\.git)?/?$", url)
        if m:
            return m.group(1)
        parsed = urlparse(url)
        if parsed.netloc.endswith("github.com") and parsed.path:
            path = parsed.path.lstrip("/")
            if path.endswith(".git"):
                path = path[:-4]
            return path.rstrip("/")
    return None


def _resolve_repo() -> str:
    if settings.github_repo:
        return settings.github_repo.strip().strip("/")
    inferred = _infer_repo_from_url()
    if inferred:
        return inferred
    raise RuntimeError(
        "GITHUB_REPO is unset and could not be inferred from REPO_HTTPS_URL/REPO_SSH_URL."
    )


def _client() -> httpx.Client:
    if not settings.github_token:
        raise RuntimeError("GITHUB_TOKEN is not set (required when VCS_PROVIDER=github).")
    return httpx.Client(
        base_url=settings.github_api_url.rstrip("/"),
        headers={
            "Authorization": f"Bearer {settings.github_token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
        timeout=30,
    )


def push_branch_and_open_mr(
    run_id: str,
    ticket_key: str,
    ticket_url: str,
    ticket_summary: str,
    branch_name: str,
    plan_summary: str,
) -> dict:
    """Open a PR. The branch is assumed to already be pushed by the worker."""
    repo = _resolve_repo()
    title = f"[{ticket_key}] {ticket_summary}"
    body = (
        f"## Automated PR\n\n"
        f"**Jira ticket**: [{ticket_key}]({ticket_url})\n"
        f"**Run ID**: `{run_id}`\n\n"
        f"### Plan summary\n{plan_summary}\n\n"
        f"---\n_This PR was opened by the coding agent. Please review before merging._"
    )

    with _client() as c:
        # Idempotency: reuse an open PR for this branch if it exists.
        existing = c.get(
            f"/repos/{repo}/pulls",
            params={"head": f"{repo.split('/')[0]}:{branch_name}", "state": "open"},
        )
        if existing.status_code == 200 and existing.json():
            pr = existing.json()[0]
            log.info("github.pr_exists", pr_number=pr["number"], pr_url=pr["html_url"])
            return {"mr_iid": pr["number"], "mr_url": pr["html_url"]}

        response = c.post(
            f"/repos/{repo}/pulls",
            json={
                "title": title,
                "head": branch_name,
                "base": settings.github_default_branch,
                "body": body,
                "draft": False,
                "maintainer_can_modify": True,
            },
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"GitHub PR create failed ({response.status_code}): {response.text[:500]}"
            )
        pr = response.json()
        log.info("github.pr_created", pr_number=pr["number"], pr_url=pr["html_url"])
        return {"mr_iid": pr["number"], "mr_url": pr["html_url"]}


def post_review_comment(mr_iid: int, verdict: str, issues: list[str], summary: str) -> None:
    repo = _resolve_repo()
    icon = ":white_check_mark:" if verdict == "pass" else ":warning:"
    body = (
        f"{icon} **Automated code review** — verdict: `{verdict}`\n\n"
        f"{summary}\n"
    )
    if issues:
        body += "\n**Issues found:**\n" + "\n".join(f"- {i}" for i in issues)

    with _client() as c:
        response = c.post(
            f"/repos/{repo}/issues/{mr_iid}/comments",
            json={"body": body},
        )
        if response.status_code >= 400:
            raise RuntimeError(
                f"GitHub comment failed ({response.status_code}): {response.text[:500]}"
            )
    log.info("github.review_comment_posted", pr_number=mr_iid, verdict=verdict)
