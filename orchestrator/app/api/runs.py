import uuid
import hashlib
from typing import Optional
from fastapi import APIRouter, Depends, HTTPException, BackgroundTasks
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy import select
from pydantic import BaseModel
import structlog

from app.db.session import get_db
from app.db.models import Run, RunEvent
from app.services.jira import fetch_ticket
from app.services.queue import enqueue_run

log = structlog.get_logger()
router = APIRouter()


class CreateRunRequest(BaseModel):
    ticket_key: str           # e.g. "ENG-123"
    force: bool = False       # bypass dedup check


class RunResponse(BaseModel):
    run_id: str
    ticket_key: str
    status: str
    created: bool             # True = new run, False = existing run returned


@router.post("", response_model=RunResponse, status_code=202)
async def create_run(
    body: CreateRunRequest,
    db: AsyncSession = Depends(get_db),
):
    """
    Accepts a Jira ticket key, validates it, deduplicates, and enqueues a run.
    Returns 202 Accepted immediately.
    """
    log.info("create_run.request", ticket_key=body.ticket_key)

    # ── Dedup: return existing live run unless force=True ──────────────────
    if not body.force:
        result = await db.execute(
            select(Run)
            .where(Run.ticket_key == body.ticket_key)
            .where(Run.status.not_in(["succeeded", "failed"]))
            .order_by(Run.created_at.desc())
            .limit(1)
        )
        existing = result.scalar_one_or_none()
        if existing:
            log.info("create_run.dedup_hit", run_id=str(existing.id))
            return RunResponse(
                run_id=str(existing.id),
                ticket_key=existing.ticket_key,
                status=existing.status,
                created=False,
            )

    # ── Fetch Jira ticket ──────────────────────────────────────────────────
    try:
        ticket = await fetch_ticket(body.ticket_key)
    except Exception as e:
        raise HTTPException(status_code=422, detail=f"Jira fetch failed: {e}")

    # ── Create run row ─────────────────────────────────────────────────────
    run = Run(
        ticket_key=body.ticket_key,
        ticket_url=ticket["url"],
        ticket_summary=ticket["summary"],
        status="pending",
    )
    db.add(run)

    event = RunEvent(
        run_id=run.id,
        event_type="run.created",
        payload={"ticket": ticket},
    )
    db.add(event)
    await db.commit()
    await db.refresh(run)

    # ── Enqueue ────────────────────────────────────────────────────────────
    await enqueue_run(str(run.id))
    log.info("create_run.enqueued", run_id=str(run.id))

    return RunResponse(
        run_id=str(run.id),
        ticket_key=run.ticket_key,
        status=run.status,
        created=True,
    )


@router.get("/{run_id}")
async def get_run(run_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(select(Run).where(Run.id == uuid.UUID(run_id)))
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    return {
        "run_id": str(run.id),
        "ticket_key": run.ticket_key,
        "status": run.status,
        "attempt": run.attempt,
        "branch_name": run.branch_name,
        "mr_url": run.mr_url,
        "plan_summary": run.plan_summary,
        "run_cost_usd": float(run.run_cost_usd) if run.run_cost_usd else None,
        "total_tokens": run.total_tokens,
        "last_error": run.last_error,
        "created_at": run.created_at.isoformat(),
        "updated_at": run.updated_at.isoformat(),
    }


@router.get("/{run_id}/events")
async def get_run_events(run_id: str, db: AsyncSession = Depends(get_db)):
    result = await db.execute(
        select(RunEvent)
        .where(RunEvent.run_id == uuid.UUID(run_id))
        .order_by(RunEvent.created_at)
    )
    events = result.scalars().all()
    return [
        {"event_type": e.event_type, "payload": e.payload, "created_at": e.created_at.isoformat()}
        for e in events
    ]


@router.post("/{run_id}/retry", status_code=202)
async def retry_run(run_id: str, db: AsyncSession = Depends(get_db)):
    """Manual rerun endpoint — the 'rerun_url' in failure notifications."""
    result = await db.execute(select(Run).where(Run.id == uuid.UUID(run_id)))
    run = result.scalar_one_or_none()
    if not run:
        raise HTTPException(status_code=404, detail="Run not found")
    if run.status not in ("failed",):
        raise HTTPException(status_code=409, detail=f"Cannot retry a run with status '{run.status}'")

    run.status = "pending"
    run.attempt += 1
    run.last_error = None
    run.error_type = None
    db.add(run)

    db.add(RunEvent(run_id=run.id, event_type="run.retry_requested", payload={"attempt": run.attempt}))
    await db.commit()

    await enqueue_run(str(run.id))
    return {"run_id": run_id, "status": "pending", "attempt": run.attempt}
