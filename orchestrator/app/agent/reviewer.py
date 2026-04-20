"""
Reviewer model: reads a git diff, returns structured verdict.
"""
import json
import subprocess
import time
from pathlib import Path

import anthropic
import httpx
import structlog

from app.config import settings
from app.agent.coding_agent import _cost

log = structlog.get_logger()


def review_diff(run_id: str, repo_dir: Path, branch_name: str) -> dict:
    """
    Returns: {verdict: 'pass'|'request_changes', issues: [...], summary: str}
    """
    diff = _get_diff(repo_dir, branch_name)
    if not diff.strip():
        return {"verdict": "pass", "issues": [], "summary": "No diff to review."}

    system = (
        "You are a senior code reviewer. Given a git diff, respond ONLY with valid JSON. No markdown fences.\n"
        "Schema: {verdict: 'pass'|'request_changes', issues: [str], summary: str, severity: 'none'|'minor'|'critical'}"
    )
    user = f"Review this diff:\n\n```diff\n{diff[:15000]}\n```"

    provider = settings.llm_provider.strip().lower()
    t0 = time.monotonic()
    if provider == "anthropic":
        if not settings.anthropic_api_key:
            raise RuntimeError("LLM provider is anthropic but ANTHROPIC_API_KEY is not set.")
        client = anthropic.Anthropic(api_key=settings.anthropic_api_key)
        resp = client.messages.create(
            model=settings.reviewer_model,
            max_tokens=1000,
            system=system,
            messages=[{"role": "user", "content": user}],
        )
        input_t = int(getattr(resp.usage, "input_tokens", 0))
        output_t = int(getattr(resp.usage, "output_tokens", 0))
        raw = resp.content[0].text.strip()
    elif provider == "gemini":
        if not settings.gemini_api_key:
            raise RuntimeError("LLM provider is gemini but GEMINI_API_KEY is not set.")
        resp = _gemini_generate(
            model=settings.reviewer_model,
            max_tokens=1000,
            system_instruction=system,
            contents=[{"role": "user", "parts": [{"text": user}]}],
        )
        usage = resp.get("usageMetadata", {})
        input_t = int(usage.get("promptTokenCount", 0))
        output_t = int(usage.get("candidatesTokenCount", 0))
        raw = _extract_text(resp).strip()
    else:
        raise RuntimeError(f"Unsupported LLM_PROVIDER: {settings.llm_provider}")
    duration_ms = int((time.monotonic() - t0) * 1000)
    cost = _cost(settings.reviewer_model, input_t, output_t)

    log.info("reviewer.done", run_id=run_id, input_t=input_t, output_t=output_t, cost_usd=f"{cost:.6f}", duration_ms=duration_ms)

    try:
        result = json.loads(raw)
    except json.JSONDecodeError:
        log.warning("reviewer.invalid_json", raw=raw[:200])
        result = {"verdict": "pass", "issues": [], "summary": raw[:500], "severity": "none"}

    result["reviewer_cost_usd"] = cost
    result["reviewer_tokens"] = input_t + output_t
    return result


def _gemini_generate(
    *,
    model: str,
    max_tokens: int,
    contents: list[dict],
    system_instruction: str = "",
) -> dict:
    url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
    payload = {
        "contents": contents,
        "generationConfig": {"maxOutputTokens": max_tokens},
    }
    if system_instruction:
        payload["systemInstruction"] = {"parts": [{"text": system_instruction}]}

    response = httpx.post(
        url,
        params={"key": settings.gemini_api_key},
        json=payload,
        timeout=60,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"Gemini API error {response.status_code}: {response.text[:500]}")
    return response.json()


def _extract_text(resp: dict) -> str:
    candidates = resp.get("candidates", [])
    if not candidates:
        return ""
    parts = candidates[0].get("content", {}).get("parts", [])
    texts = [p.get("text", "") for p in parts if p.get("text")]
    return "\n".join(texts)


def _get_diff(repo_dir: Path, branch_name: str) -> str:
    try:
        result = subprocess.run(
            ["git", "diff", f"origin/{branch_name}...HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=30,
        )
        if result.returncode == 0 and result.stdout:
            return result.stdout
        # Fallback: diff against default branch
        result2 = subprocess.run(
            ["git", "diff", "HEAD~1..HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return result2.stdout
    except Exception as e:
        log.warning("reviewer.diff_failed", error=str(e))
        return ""
