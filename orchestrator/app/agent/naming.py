"""
Branch name and commit message rendering.

Templates come from settings and support these placeholders:

- {ticket_key}        e.g. "DEV-7230"
- {ticket_key_lower}  e.g. "dev-7230"
- {ticket_number}     the numeric suffix, e.g. "7230"
- {ticket_project}    the project prefix, e.g. "DEV"
- {summary}           the ticket summary as-is (newlines stripped)
- {summary_slug}      lowercase, dashed, alnum-only, truncated to ~50 chars
- {type}              conventional-commit type, default "feat" (see commit_type arg)
"""
from __future__ import annotations

import re
from typing import Any

from app.config import settings


_ALNUM_RE = re.compile(r"[^a-zA-Z0-9]+")


def _slugify(text: str, max_len: int = 50) -> str:
    s = _ALNUM_RE.sub("-", (text or "").strip().lower()).strip("-")
    return s[:max_len].rstrip("-")


def _split_ticket_key(ticket_key: str) -> tuple[str, str]:
    """Return (project, number). For 'DEV-7230' -> ('DEV', '7230')."""
    m = re.match(r"^([A-Za-z][A-Za-z0-9]*)-(\d+)$", (ticket_key or "").strip())
    if m:
        return m.group(1).upper(), m.group(2)
    return (ticket_key or "").strip(), ""


def _placeholders(ticket: dict[str, Any], commit_type: str) -> dict[str, str]:
    key = (ticket.get("key") or "").strip()
    project, number = _split_ticket_key(key)
    summary = (ticket.get("summary") or "").replace("\n", " ").replace("\r", " ").strip()
    return {
        "ticket_key": key,
        "ticket_key_lower": key.lower(),
        "ticket_number": number,
        "ticket_project": project,
        "summary": summary,
        "summary_slug": _slugify(summary),
        "type": commit_type or "feat",
    }


def render_branch_name(ticket: dict[str, Any]) -> str:
    template = settings.branch_name_template or "{ticket_key}"
    values = _placeholders(ticket, commit_type="feat")
    name = template.format(**values)
    return name.strip()


def render_commit_message(ticket: dict[str, Any], commit_type: str = "feat") -> str:
    template = settings.commit_message_template or "{type}({ticket_key}): {summary}"
    values = _placeholders(ticket, commit_type=commit_type)
    message = template.format(**values)
    return message.strip()
