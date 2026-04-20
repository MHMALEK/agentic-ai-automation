"""
GitLab integration: push branch, open MR, post reviewer comment.
"""
import re
from urllib.parse import urlparse

import gitlab
import structlog
from app.config import settings

log = structlog.get_logger()


def _infer_project_path_from_repo_url() -> str | None:
    """
    Try to extract 'group/subgroup/repo' from REPO_HTTPS_URL or REPO_SSH_URL,
    e.g. 'https://oauth2:TOKEN@gitlab.com/your-group/sub-group/your-repo.git'
    -> 'your-group/sub-group/your-repo'.
    """
    for url in (settings.repo_https_url, settings.repo_ssh_url):
        if not url:
            continue
        # Handle SSH form: git@host:group/repo.git
        m = re.match(r"^[\w.-]+@[^:]+:(.+?)(?:\.git)?/?$", url)
        if m:
            return m.group(1)
        # Handle HTTPS form
        parsed = urlparse(url)
        if parsed.path:
            path = parsed.path.lstrip("/")
            if path.endswith(".git"):
                path = path[:-4]
            return path.rstrip("/")
    return None


def _resolve_project_id(gl: "gitlab.Gitlab") -> int | str:
    """
    Use settings.gitlab_project_id if it looks like a real numeric ID,
    otherwise fall back to the project path inferred from the repo URL.
    """
    pid = settings.gitlab_project_id
    # 12345678 is the placeholder from .env.example — don't trust it.
    if isinstance(pid, int) and pid > 0 and pid != 12345678:
        return pid
    path = _infer_project_path_from_repo_url()
    if not path:
        raise RuntimeError(
            "GITLAB_PROJECT_ID is unset/placeholder and we could not infer the "
            "project path from REPO_HTTPS_URL/REPO_SSH_URL. Set GITLAB_PROJECT_ID "
            "to the numeric project ID, or fix the repo URL."
        )
    log.info("gitlab.resolved_project_path", path=path)
    return path


def get_project():
    gl = gitlab.Gitlab(settings.gitlab_url, private_token=settings.gitlab_token)
    gl.auth()
    return gl.projects.get(_resolve_project_id(gl))


def push_branch_and_open_mr(
    run_id: str,
    ticket_key: str,
    ticket_url: str,
    ticket_summary: str,
    branch_name: str,
    plan_summary: str,
) -> dict:
    """
    The branch is already pushed by the agent's git commands.
    This creates the MR via the API.
    """
    project = get_project()

    # Check if MR already exists for this branch (idempotency)
    mrs = project.mergerequests.list(source_branch=branch_name, state="opened")
    if mrs:
        mr = mrs[0]
        log.info("gitlab.mr_exists", mr_iid=mr.iid, mr_url=mr.web_url)
        return {"mr_iid": mr.iid, "mr_url": mr.web_url}

    mr = project.mergerequests.create({
        "source_branch": branch_name,
        "target_branch": settings.gitlab_default_branch,
        "title": f"[{ticket_key}] {ticket_summary}",
        "description": (
            f"## Automated PR\n\n"
            f"**Jira ticket**: [{ticket_key}]({ticket_url})\n"
            f"**Run ID**: `{run_id}`\n\n"
            f"### Plan summary\n{plan_summary}\n\n"
            f"---\n_This MR was opened by the coding agent. Please review before merging._"
        ),
        "remove_source_branch": True,
        "squash": False,
    })
    log.info("gitlab.mr_created", mr_iid=mr.iid, mr_url=mr.web_url)
    return {"mr_iid": mr.iid, "mr_url": mr.web_url}


def post_review_comment(mr_iid: int, verdict: str, issues: list[str], summary: str) -> None:
    project = get_project()
    mr = project.mergerequests.get(mr_iid)

    icon = ":white_check_mark:" if verdict == "pass" else ":warning:"
    body = (
        f"{icon} **Automated code review** — verdict: `{verdict}`\n\n"
        f"{summary}\n"
    )
    if issues:
        body += "\n**Issues found:**\n" + "\n".join(f"- {i}" for i in issues)

    mr.notes.create({"body": body})
    log.info("gitlab.review_comment_posted", mr_iid=mr_iid, verdict=verdict)
