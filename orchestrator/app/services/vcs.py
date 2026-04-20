"""
VCS provider dispatcher.

Selects between the GitLab and GitHub implementations based on
settings.vcs_provider. Callers should import from this module rather than
from services.gitlab / services.github directly, so the worker stays
provider-agnostic.
"""
from __future__ import annotations

import structlog

from app.config import settings
from app.services import github as github_svc
from app.services import gitlab as gitlab_svc

log = structlog.get_logger()


def _provider() -> str:
    return (settings.vcs_provider or "gitlab").strip().lower()


def push_branch_and_open_mr(
    run_id: str,
    ticket_key: str,
    ticket_url: str,
    ticket_summary: str,
    branch_name: str,
    plan_summary: str,
) -> dict:
    p = _provider()
    log.info("vcs.open_mr", provider=p, branch=branch_name)
    if p == "github":
        return github_svc.push_branch_and_open_mr(
            run_id=run_id,
            ticket_key=ticket_key,
            ticket_url=ticket_url,
            ticket_summary=ticket_summary,
            branch_name=branch_name,
            plan_summary=plan_summary,
        )
    if p == "gitlab":
        return gitlab_svc.push_branch_and_open_mr(
            run_id=run_id,
            ticket_key=ticket_key,
            ticket_url=ticket_url,
            ticket_summary=ticket_summary,
            branch_name=branch_name,
            plan_summary=plan_summary,
        )
    raise RuntimeError(f"Unsupported VCS_PROVIDER: {settings.vcs_provider}")


def post_review_comment(mr_iid: int, verdict: str, issues: list[str], summary: str) -> None:
    p = _provider()
    if p == "github":
        return github_svc.post_review_comment(mr_iid, verdict, issues, summary)
    if p == "gitlab":
        return gitlab_svc.post_review_comment(mr_iid, verdict, issues, summary)
    raise RuntimeError(f"Unsupported VCS_PROVIDER: {settings.vcs_provider}")
