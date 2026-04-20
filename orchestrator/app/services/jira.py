import httpx
from app.config import settings


async def fetch_ticket(ticket_key: str) -> dict:
    """
    Fetch a Jira ticket and return a normalized dict.
    Uses Jira REST API v3.
    """
    url = f"{settings.jira_base_url}/rest/api/3/issue/{ticket_key}"
    auth = (settings.jira_user_email, settings.jira_api_token)

    async with httpx.AsyncClient(timeout=15) as client:
        resp = await client.get(url, auth=auth)
        resp.raise_for_status()
        data = resp.json()

    fields = data.get("fields", {})

    # Extract plain text from Jira's Atlassian Document Format description
    description = _adf_to_text(fields.get("description") or {})

    return {
        "key": ticket_key,
        "url": f"{settings.jira_base_url}/browse/{ticket_key}",
        "summary": fields.get("summary", ""),
        "description": description,
        "status": fields.get("status", {}).get("name", ""),
        "issue_type": fields.get("issuetype", {}).get("name", ""),
        "priority": fields.get("priority", {}).get("name", ""),
        "assignee": (fields.get("assignee") or {}).get("displayName", ""),
        "labels": fields.get("labels", []),
        "raw": data,  # available for the planner if needed
    }


def _adf_to_text(adf: dict) -> str:
    """
    Minimal Atlassian Document Format → plain text extractor.
    Good enough for the planner prompt; not a full renderer.
    """
    if not adf or adf.get("type") != "doc":
        return str(adf) if adf else ""

    parts = []

    def walk(node: dict):
        t = node.get("type", "")
        if t == "text":
            parts.append(node.get("text", ""))
        elif t in ("paragraph", "heading", "listItem", "blockquote"):
            for child in node.get("content", []):
                walk(child)
            parts.append("\n")
        elif t == "bulletList":
            for child in node.get("content", []):
                parts.append("• ")
                walk(child)
        elif t == "orderedList":
            for i, child in enumerate(node.get("content", []), 1):
                parts.append(f"{i}. ")
                walk(child)
        elif t == "codeBlock":
            for child in node.get("content", []):
                walk(child)
        else:
            for child in node.get("content", []):
                walk(child)

    for block in adf.get("content", []):
        walk(block)

    return "".join(parts).strip()
