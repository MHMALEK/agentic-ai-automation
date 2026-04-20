"""
OpenCode-based coding agent.

Shells out to the `opencode` CLI (https://opencode.ai) inside the cloned
repo. OpenCode does NOT auto-commit, so after its run we stage and commit
any changes ourselves.

Returns an AgentResult structurally compatible with
app.agent.coding_agent.AgentResult so worker.py does not care which
backend produced the result.
"""
import json
import os
import re
import signal
import subprocess
import time
from pathlib import Path

import structlog

from app.config import settings
from app.agent.coding_agent import AgentResult
from app.agent.naming import render_branch_name, render_commit_message

log = structlog.get_logger()


# Fallback regex for OpenCode's default text output (best-effort).
_COST_RE = re.compile(r"\$\s*([\d.]+)", re.IGNORECASE)
_TOKENS_RE = re.compile(r"([\d.,]+)\s*([kKmM]?)\s*(?:input|sent)", re.IGNORECASE)


def _provider_id_for(model: str) -> str:
    """Map our LLM_PROVIDER to OpenCode's Models.dev provider id."""
    provider = settings.llm_provider.strip().lower()
    if provider == "gemini":
        return "google"
    if provider == "anthropic":
        return "anthropic"
    return provider


def _qualified_model_name(model: str) -> str:
    """Translate short names to OpenCode's `provider/model` format."""
    if "/" in model:
        return model
    return f"{_provider_id_for(model)}/{model}"


def _build_task_prompt(ticket: dict) -> str:
    description = (ticket.get("description") or "").strip()
    if len(description) > 4000:
        description = description[:4000] + "\n\n[description truncated]"
    return (
        f"Implement the following Jira ticket end-to-end.\n\n"
        f"Ticket: {ticket['key']} - {ticket.get('summary', '')}\n\n"
        f"Description:\n{description}\n\n"
        f"Requirements:\n"
        f"- Make the minimal set of changes needed to satisfy the ticket.\n"
        f"- Follow the existing code style and conventions of the repo.\n"
        f"- If a test command exists, run it and ensure it passes.\n"
        f"- Edit files directly; you do not need to commit (the caller will commit).\n"
    )


def _git(repo_dir: Path, *args: str, timeout: int = 30) -> subprocess.CompletedProcess:
    return subprocess.run(
        ["git", *args],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def _has_changes(repo_dir: Path) -> bool:
    result = _git(repo_dir, "status", "--porcelain")
    return bool(result.stdout.strip())


def _head_sha(repo_dir: Path) -> str:
    result = _git(repo_dir, "rev-parse", "HEAD", timeout=10)
    return result.stdout.strip()


def _parse_opencode_output(stdout: str, stderr: str) -> dict:
    """
    Best-effort parse of OpenCode's output for tokens and cost.

    With --format json, OpenCode prints one JSON event per line. The final
    event often contains cost/token metadata. We look for any JSON object
    with usage-shaped fields and aggregate.
    """
    input_tokens = 0
    output_tokens = 0
    cost_usd = 0.0
    saw_structured = False

    for line in stdout.splitlines():
        line = line.strip()
        if not (line.startswith("{") and line.endswith("}")):
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        saw_structured = True

        usage = event.get("usage") or event.get("tokens") or {}
        if isinstance(usage, dict):
            input_tokens += int(usage.get("input_tokens") or usage.get("input") or usage.get("prompt") or 0)
            output_tokens += int(usage.get("output_tokens") or usage.get("output") or usage.get("completion") or 0)

        cost = event.get("cost")
        if isinstance(cost, dict):
            try:
                cost_usd += float(cost.get("total") or cost.get("usd") or 0)
            except (TypeError, ValueError):
                pass
        elif isinstance(cost, (int, float)):
            cost_usd += float(cost)

    if not saw_structured:
        m = _COST_RE.search(stdout + "\n" + stderr)
        if m:
            try:
                cost_usd = float(m.group(1))
            except ValueError:
                cost_usd = 0.0

    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
    }


class OpenCodeAgent:
    """Drop-in replacement for app.agent.coding_agent.CodingAgent."""

    def __init__(self, run_id: str, ticket: dict, repo_dir: Path):
        self.run_id = run_id
        self.ticket = ticket
        self.repo_dir = Path(repo_dir)
        self.result = AgentResult()
        self._log = log.bind(run_id=run_id, ticket_key=ticket["key"], backend="opencode")

    def run(self) -> AgentResult:
        try:
            self._validate_credentials()
            branch = self._create_branch(self.ticket["key"])
            self.result.branch_name = branch

            base_sha = _head_sha(self.repo_dir)
            self._log.info("opencode.start", branch=branch, base_sha=base_sha[:8])

            stdout, stderr, returncode, duration_ms = self._run_opencode()

            usage = _parse_opencode_output(stdout, stderr)
            model = _qualified_model_name(settings.coder_model)
            self.result.total_input_tokens = usage["input_tokens"]
            self.result.total_output_tokens = usage["output_tokens"]
            self.result.total_cost_usd = usage["cost_usd"]
            self.result.model_calls.append({
                "role": "coder",
                "model": model,
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "cost_usd": usage["cost_usd"],
                "duration_ms": duration_ms,
            })

            if returncode != 0:
                tail = (stderr or stdout)[-2000:]
                self.result.error = f"OpenCode exited with code {returncode}: {tail}"
                self.result.error_type = "transient"
                return self.result

            if not _has_changes(self.repo_dir):
                self.result.error = "OpenCode produced no changes."
                self.result.error_type = "deterministic"
                return self.result

            commit_msg = render_commit_message(self.ticket)
            add = _git(self.repo_dir, "add", "-A")
            if add.returncode != 0:
                self.result.error = f"git add failed: {add.stderr[-500:]}"
                self.result.error_type = "transient"
                return self.result
            commit = _git(self.repo_dir, "commit", "-m", commit_msg)
            if commit.returncode != 0:
                self.result.error = f"git commit failed: {commit.stderr[-500:]}"
                self.result.error_type = "transient"
                return self.result

            self.result.commit_sha = _head_sha(self.repo_dir)
            self.result.plan_summary = f"OpenCode edited the repo using {model}; committed by worker."
            self.result.success = True
            self._log.info(
                "opencode.done",
                commit=self.result.commit_sha[:8],
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                cost_usd=f"{usage['cost_usd']:.4f}",
            )
            return self.result

        except Exception as e:
            self.result.error = str(e)
            self.result.error_type = "transient"
            self._log.error("opencode.failed", error=str(e))
            return self.result

    def _validate_credentials(self) -> None:
        provider = settings.llm_provider.strip().lower()
        if provider == "gemini" and not settings.gemini_api_key:
            raise RuntimeError("LLM_PROVIDER=gemini but GEMINI_API_KEY is not set.")
        if provider == "anthropic" and not settings.anthropic_api_key:
            raise RuntimeError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set.")

    def _create_branch(self, ticket_key: str) -> str:
        branch = render_branch_name(self.ticket)
        subprocess.run(
            ["git", "checkout", "-b", branch],
            cwd=self.repo_dir,
            check=True,
            timeout=15,
        )
        return branch

    def _run_opencode(self) -> tuple[str, str, int, int]:
        prompt = _build_task_prompt(self.ticket)
        model = _qualified_model_name(settings.coder_model)

        env = os.environ.copy()
        if settings.gemini_api_key:
            env["GEMINI_API_KEY"] = settings.gemini_api_key
            env["GOOGLE_GENERATIVE_AI_API_KEY"] = settings.gemini_api_key
        if settings.anthropic_api_key:
            env["ANTHROPIC_API_KEY"] = settings.anthropic_api_key

        cmd = [
            "opencode", "run",
            "--model", model,
            "--format", "json",
            "--dangerously-skip-permissions",
            "--dir", str(self.repo_dir),
            prompt,
        ]
        self._log.info("opencode.invoke", model=model)

        # OpenCode spawns multiple Node child processes (LSP servers, etc.).
        # Run in a new process group so we can kill the whole tree on timeout
        # without hanging on communicate() due to pipes still held by children.
        t0 = time.monotonic()
        proc = subprocess.Popen(
            cmd,
            cwd=self.repo_dir,
            env=env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            start_new_session=True,
        )
        try:
            stdout, stderr = proc.communicate(timeout=settings.agent_timeout_seconds)
            duration_ms = int((time.monotonic() - t0) * 1000)
            return stdout or "", stderr or "", proc.returncode, duration_ms
        except subprocess.TimeoutExpired:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
            except (ProcessLookupError, PermissionError):
                proc.kill()
            try:
                stdout, stderr = proc.communicate(timeout=10)
            except subprocess.TimeoutExpired:
                stdout, stderr = "", ""
            duration_ms = int((time.monotonic() - t0) * 1000)
            stderr = (stderr or "") + f"\n[OpenCode timed out after {settings.agent_timeout_seconds}s]"
            return stdout or "", stderr, 124, duration_ms
