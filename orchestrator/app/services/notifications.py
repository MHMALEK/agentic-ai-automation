import httpx
import structlog
from app.config import settings

log = structlog.get_logger()


async def notify(event_type: str, payload: dict) -> None:
    """
    Send a Slack notification. Silently skips if SLACK_WEBHOOK_URL is not set.
    """
    if not settings.slack_webhook_url:
        log.debug("notify.skipped_no_webhook", event_type=event_type)
        return

    message = _build_message(event_type, payload)
    try:
        async with httpx.AsyncClient(timeout=10) as client:
            resp = await client.post(settings.slack_webhook_url, json=message)
            resp.raise_for_status()
    except Exception as e:
        log.warning("notify.failed", event_type=event_type, error=str(e))


def _build_message(event_type: str, payload: dict) -> dict:
    run_id = payload.get("run_id", "?")
    ticket_key = payload.get("ticket_key", "?")
    ticket_url = payload.get("ticket_url", "#")
    rerun_url = f"http://localhost:8000/runs/{run_id}/retry"

    if event_type == "run.started":
        return {
            "text": f":robot_face: Run started for <{ticket_url}|{ticket_key}>",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn",
                    "text": f":robot_face: *Run started*\n<{ticket_url}|{ticket_key}> — `{run_id[:8]}`\n>{payload.get('plan_summary', '')}"}}
            ]
        }
    elif event_type == "run.succeeded":
        mr_url = payload.get("mr_url", "#")
        cost = payload.get("run_cost_usd", 0)
        tokens = payload.get("total_tokens", 0)
        return {
            "text": f":white_check_mark: MR opened for {ticket_key}",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn",
                    "text": f":white_check_mark: *MR opened* for <{ticket_url}|{ticket_key}>\n<{mr_url}|View merge request>\nCost: `${cost:.4f}` · Tokens: `{tokens:,}`"}}
            ]
        }
    elif event_type == "run.failed":
        error = payload.get("last_error", "unknown")
        attempt = payload.get("attempt", 1)
        return {
            "text": f":x: Run failed for {ticket_key} (attempt {attempt})",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn",
                    "text": f":x: *Run failed* for <{ticket_url}|{ticket_key}> (attempt {attempt})\n```{error[:300]}```"}},
                {"type": "actions", "elements": [
                    {"type": "button", "text": {"type": "plain_text", "text": "Retry run"},
                     "url": rerun_url, "style": "danger"}
                ]}
            ]
        }
    elif event_type == "review.blocked":
        mr_url = payload.get("mr_url", "#")
        issues = payload.get("issues", [])
        return {
            "text": f":warning: Review blocked MR for {ticket_key}",
            "blocks": [
                {"type": "section", "text": {"type": "mrkdwn",
                    "text": f":warning: *Review flagged issues* on <{mr_url}|MR for {ticket_key}>\n" +
                            "\n".join(f"• {i}" for i in issues[:5])}}
            ]
        }
    else:
        return {"text": f"[{event_type}] {payload}"}
