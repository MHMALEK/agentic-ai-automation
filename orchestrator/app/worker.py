"""
Worker: polls Redis queue, runs the coding agent, updates DB, notifies.
Runs as a separate process: `python -m app.worker`
"""
import asyncio
import os
import subprocess
import tempfile
import uuid
from pathlib import Path

import structlog
from sqlalchemy.ext.asyncio import create_async_engine, async_sessionmaker, AsyncSession
from sqlalchemy import select

from app.config import settings
from app.db.models import Run, RunEvent, ModelCall
from app.db.session import AsyncSessionLocal
from app.services.queue import dequeue_run
from app.services.notifications import notify
from app.agent.coding_agent import CodingAgent as CustomCodingAgent
from app.agent.aider_agent import AiderAgent
from app.agent.opencode_agent import OpenCodeAgent
from app.agent.reviewer import review_diff
from app.services.vcs import push_branch_and_open_mr, post_review_comment

log = structlog.get_logger()

# Configure structured logging
import logging
import sys
structlog.configure(
    processors=[
        structlog.contextvars.merge_contextvars,
        structlog.processors.add_log_level,
        structlog.processors.TimeStamper(fmt="iso"),
        structlog.dev.ConsoleRenderer() if settings.environment == "local" else structlog.processors.JSONRenderer(),
    ],
    wrapper_class=structlog.make_filtering_bound_logger(logging.getLevelName(settings.log_level)),
    context_class=dict,
    logger_factory=structlog.PrintLoggerFactory(sys.stdout),
)


async def process_run(run_id: str) -> None:
    log_ = log.bind(run_id=run_id)
    log_.info("worker.processing")

    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Run).where(Run.id == uuid.UUID(run_id)))
        run = result.scalar_one_or_none()
        if not run:
            log_.warning("worker.run_not_found")
            return
        if run.status not in ("pending",):
            log_.warning("worker.unexpected_status", status=run.status)
            return

        ticket = {
            "key": run.ticket_key,
            "url": run.ticket_url or "",
            "summary": run.ticket_summary or "",
            "description": run.metadata_.get("ticket", {}).get("description", ""),
        }

    # ── Clone repo ─────────────────────────────────────────────────────────
    with tempfile.TemporaryDirectory(prefix=f"agent-{run_id[:8]}-") as tmpdir:
        repo_dir = Path(tmpdir) / "repo"
        try:
            await _update_status(run_id, "cloning")
            _clone_repo(repo_dir)
        except Exception as e:
            await _fail_run(run_id, str(e), "transient")
            return

        # ── Run agent ─────────────────────────────────────────────────────
        await _update_status(run_id, "planning")
        await notify("run.started", {
            "run_id": run_id,
            "ticket_key": ticket["key"],
            "ticket_url": ticket["url"],
            "plan_summary": "Planning...",
        })

        backend = settings.agent_backend.strip().lower()
        if backend == "aider":
            agent = AiderAgent(run_id=run_id, ticket=ticket, repo_dir=repo_dir)
        elif backend == "opencode":
            agent = OpenCodeAgent(run_id=run_id, ticket=ticket, repo_dir=repo_dir)
        elif backend == "custom":
            agent = CustomCodingAgent(run_id=run_id, ticket=ticket, repo_dir=repo_dir)
        else:
            await _fail_run(run_id, f"Unknown AGENT_BACKEND: {backend}", "deterministic")
            return
        log_.info("worker.agent_backend", backend=backend)
        agent_result = agent.run()

        # ── Persist model calls ────────────────────────────────────────────
        async with AsyncSessionLocal() as db:
            for call in agent_result.model_calls:
                db.add(ModelCall(run_id=uuid.UUID(run_id), **call))
            await db.commit()

        if not agent_result.success:
            await _fail_run(run_id, agent_result.error, agent_result.error_type,
                            cost=agent_result.total_cost_usd, tokens=agent_result.total_input_tokens + agent_result.total_output_tokens)
            await notify("run.failed", {
                "run_id": run_id,
                "ticket_key": ticket["key"],
                "ticket_url": ticket["url"],
                "attempt": 1,
                "last_error": agent_result.error,
            })
            return

        # ── Push branch + open MR ─────────────────────────────────────────
        await _update_status(run_id, "opening_mr")
        try:
            pushed_branch = _push_branch(repo_dir, agent_result.branch_name, run_id)
            agent_result.branch_name = pushed_branch
            mr = push_branch_and_open_mr(
                run_id=run_id,
                ticket_key=ticket["key"],
                ticket_url=ticket["url"],
                ticket_summary=ticket["summary"],
                branch_name=pushed_branch,
                plan_summary=agent_result.plan_summary,
            )
        except Exception as e:
            await _fail_run(run_id, f"VCS error: {e}", "transient")
            return

        # ── Reviewer pass ─────────────────────────────────────────────────
        await _update_status(run_id, "reviewing")
        try:
            review = review_diff(run_id, repo_dir, agent_result.branch_name)
            post_review_comment(mr["mr_iid"], review["verdict"], review.get("issues", []), review.get("summary", ""))

            if review.get("severity") == "critical":
                await notify("review.blocked", {
                    "run_id": run_id,
                    "ticket_key": ticket["key"],
                    "mr_url": mr["mr_url"],
                    "issues": review.get("issues", []),
                })
        except Exception as e:
            log_.warning("worker.reviewer_failed", error=str(e))
            # Don't fail the run if reviewer crashes — MR is still open

        # ── Mark succeeded ────────────────────────────────────────────────
        total_cost = agent_result.total_cost_usd + review.get("reviewer_cost_usd", 0)
        total_tokens = (agent_result.total_input_tokens + agent_result.total_output_tokens
                        + review.get("reviewer_tokens", 0))

        async with AsyncSessionLocal() as db:
            result = await db.execute(select(Run).where(Run.id == uuid.UUID(run_id)))
            run = result.scalar_one()
            run.status = "succeeded"
            run.branch_name = agent_result.branch_name
            run.mr_url = mr["mr_url"]
            run.mr_iid = mr["mr_iid"]
            run.plan_summary = agent_result.plan_summary
            run.run_cost_usd = total_cost
            run.total_tokens = total_tokens
            db.add(RunEvent(run_id=uuid.UUID(run_id), event_type="run.succeeded",
                            payload={"mr_url": mr["mr_url"], "cost_usd": total_cost}))
            await db.commit()

        await notify("run.succeeded", {
            "run_id": run_id,
            "ticket_key": ticket["key"],
            "ticket_url": ticket["url"],
            "mr_url": mr["mr_url"],
            "run_cost_usd": total_cost,
            "total_tokens": total_tokens,
        })
        log_.info("worker.succeeded", mr_url=mr["mr_url"], cost_usd=total_cost)


# ── Helpers ────────────────────────────────────────────────────────────────

def _clone_repo(repo_dir: Path) -> None:
    url = settings.repo_https_url or settings.repo_ssh_url
    if not url:
        raise ValueError("Set REPO_HTTPS_URL or REPO_SSH_URL in .env")
    subprocess.run(["git", "clone", url, str(repo_dir)], check=True, timeout=120)

    committer_email = (settings.git_committer_email or settings.jira_user_email or "").strip()
    committer_name = (settings.git_committer_name or "Coding Agent").strip()
    if not committer_email:
        raise ValueError(
            "No git committer email configured. Set GIT_COMMITTER_EMAIL (or JIRA_USER_EMAIL) "
            "to an email verified on your GitLab account."
        )
    subprocess.run(["git", "config", "user.email", committer_email], cwd=repo_dir, check=True)
    subprocess.run(["git", "config", "user.name", committer_name], cwd=repo_dir, check=True)


def _push_branch(repo_dir: Path, branch_name: str, run_id: str) -> str:
    """
    Push `branch_name` to origin. If it's rejected as non-fast-forward
    (a stale branch with the same name exists on the remote), rename the
    local branch with a short unique suffix and push that instead.
    Returns the branch name that was actually pushed.
    """
    def _do_push(name: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "push", "-u", "origin", name],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )

    result = _do_push(branch_name)
    if result.returncode == 0:
        return branch_name

    stderr = (result.stderr or "") + (result.stdout or "")
    if "non-fast-forward" in stderr or "rejected" in stderr:
        unique = f"{branch_name}-{run_id[:8]}"
        rename = subprocess.run(
            ["git", "branch", "-m", branch_name, unique],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if rename.returncode != 0:
            raise RuntimeError(
                f"git push rejected and could not rename branch to {unique}: {rename.stderr.strip()}"
            )
        log.warning("worker.push_retried_with_unique_branch", original=branch_name, unique=unique)
        retry = _do_push(unique)
        if retry.returncode == 0:
            return unique
        detail = (retry.stderr or retry.stdout or "").strip()[-1500:]
        raise RuntimeError(f"git push failed after rename (exit {retry.returncode}): {detail}")

    detail = stderr.strip()[-1500:]
    raise RuntimeError(f"git push failed (exit {result.returncode}): {detail}")


async def _update_status(run_id: str, status: str) -> None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Run).where(Run.id == uuid.UUID(run_id)))
        run = result.scalar_one()
        run.status = status
        db.add(RunEvent(run_id=uuid.UUID(run_id), event_type=f"run.{status}", payload={}))
        await db.commit()


async def _fail_run(run_id: str, error: str, error_type: str, cost: float = 0, tokens: int = 0) -> None:
    async with AsyncSessionLocal() as db:
        result = await db.execute(select(Run).where(Run.id == uuid.UUID(run_id)))
        run = result.scalar_one()
        run.status = "failed"
        run.last_error = error[:2000]
        run.error_type = error_type
        run.run_cost_usd = cost
        run.total_tokens = tokens
        db.add(RunEvent(run_id=uuid.UUID(run_id), event_type="run.failed",
                        payload={"error": error, "error_type": error_type}))
        await db.commit()
    log.error("worker.run_failed", run_id=run_id, error_type=error_type, error=error[:200])


# ── Main polling loop ──────────────────────────────────────────────────────

async def main():
    log.info("worker.started", redis=settings.redis_url)
    while True:
        try:
            run_id = await dequeue_run(timeout=5)
            if run_id:
                await process_run(run_id)
        except KeyboardInterrupt:
            log.info("worker.shutdown")
            break
        except Exception as e:
            log.error("worker.loop_error", error=str(e))
            await asyncio.sleep(2)


if __name__ == "__main__":
    asyncio.run(main())
