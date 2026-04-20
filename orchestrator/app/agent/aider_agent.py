"""
Aider-based coding agent.

Shells out to the `aider` CLI inside the cloned repo. Aider handles
repo map, file selection, edits, and commits. We handle branch creation
before, and push + MR opening after (in worker.py).

Returns an AgentResult that is structurally compatible with
app.agent.coding_agent.AgentResult so worker.py does not need to care
about which backend produced the result.
"""
import os
import re
import subprocess
import time
from pathlib import Path

import structlog

from app.config import settings
from app.agent.coding_agent import AgentResult
from app.agent.naming import render_branch_name, render_commit_message

log = structlog.get_logger()


# Aider prints a session summary like:
#   Tokens: 5.1k sent, 820 received.
#   Cost: $0.02 message, $0.04 session.
# These regexes are intentionally loose to survive minor Aider version drift.
_TOKENS_RE = re.compile(
    r"Tokens?:\s*([\d.,]+)\s*([kKmM]?)\s*sent[^\d]+([\d.,]+)\s*([kKmM]?)\s*received",
)
_COST_RE = re.compile(r"\$\s*([\d.]+)\s*session", re.IGNORECASE)


def _scale(num_str: str, suffix: str) -> int:
    try:
        n = float(num_str.replace(",", ""))
    except ValueError:
        return 0
    s = suffix.lower()
    if s == "k":
        n *= 1_000
    elif s == "m":
        n *= 1_000_000
    return int(n)


def _parse_aider_output(text: str) -> dict:
    """Best-effort parse of Aider's stdout for tokens + cost."""
    input_tokens = 0
    output_tokens = 0
    cost_usd = 0.0

    for match in _TOKENS_RE.finditer(text):
        sent = _scale(match.group(1), match.group(2))
        recv = _scale(match.group(3), match.group(4))
        input_tokens += sent
        output_tokens += recv

    cost_matches = _COST_RE.findall(text)
    if cost_matches:
        try:
            cost_usd = float(cost_matches[-1])
        except ValueError:
            cost_usd = 0.0

    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cost_usd": cost_usd,
    }


def _qualified_model_name(model: str) -> str:
    """Translate our short model names into Aider/LiteLLM provider-prefixed names."""
    if "/" in model:
        return model
    provider = settings.llm_provider.strip().lower()
    if provider == "gemini":
        return f"gemini/{model}"
    if provider == "anthropic":
        return f"anthropic/{model}"
    return model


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
        f"- Commit your changes with a clear message that references {ticket['key']}.\n"
    )


def _git_head_sha(repo_dir: Path) -> str:
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return result.stdout.strip()
    except Exception:
        return ""


def _has_uncommitted_changes(repo_dir: Path) -> bool:
    try:
        result = subprocess.run(
            ["git", "status", "--porcelain"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return bool(result.stdout.strip())
    except Exception:
        return False


def _commit_count_since(repo_dir: Path, base_sha: str) -> int:
    if not base_sha:
        return 0
    try:
        result = subprocess.run(
            ["git", "rev-list", "--count", f"{base_sha}..HEAD"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
        return int(result.stdout.strip() or "0")
    except Exception:
        return 0


class AiderAgent:
    """Drop-in replacement for app.agent.coding_agent.CodingAgent."""

    def __init__(self, run_id: str, ticket: dict, repo_dir: Path):
        self.run_id = run_id
        self.ticket = ticket
        self.repo_dir = Path(repo_dir)
        self.result = AgentResult()
        self._log = log.bind(run_id=run_id, ticket_key=ticket["key"], backend="aider")

    def run(self) -> AgentResult:
        try:
            self._validate_credentials()
            branch = self._create_branch()
            self.result.branch_name = branch
            self._exclude_aider_artifacts()

            base_sha = _git_head_sha(self.repo_dir)
            self._log.info("aider.start", branch=branch, base_sha=base_sha[:8])

            stdout, stderr, returncode, duration_ms = self._run_aider()

            usage = _parse_aider_output(stdout + "\n" + stderr)
            self.result.total_input_tokens = usage["input_tokens"]
            self.result.total_output_tokens = usage["output_tokens"]
            self.result.total_cost_usd = usage["cost_usd"]
            self.result.model_calls.append({
                "role": "coder",
                "model": _qualified_model_name(settings.coder_model),
                "input_tokens": usage["input_tokens"],
                "output_tokens": usage["output_tokens"],
                "cost_usd": usage["cost_usd"],
                "duration_ms": duration_ms,
            })

            if returncode != 0:
                tail = (stderr or stdout)[-2000:]
                self.result.error = f"Aider exited with code {returncode}: {tail}"
                self.result.error_type = "transient"
                return self.result

            # Aider ran with --no-auto-commits; commit any pending changes ourselves
            # using the project's commit-message convention.
            if _has_uncommitted_changes(self.repo_dir):
                commit_msg = render_commit_message(self.ticket)
                add = subprocess.run(
                    ["git", "add", "-A"], cwd=self.repo_dir,
                    capture_output=True, text=True, timeout=30, check=False,
                )
                if add.returncode != 0:
                    self.result.error = f"git add failed: {add.stderr[-500:]}"
                    self.result.error_type = "transient"
                    return self.result
                commit = subprocess.run(
                    ["git", "commit", "-m", commit_msg], cwd=self.repo_dir,
                    capture_output=True, text=True, timeout=30, check=False,
                )
                if commit.returncode != 0:
                    self.result.error = f"git commit failed: {commit.stderr[-500:]}"
                    self.result.error_type = "transient"
                    return self.result

            commits_made = _commit_count_since(self.repo_dir, base_sha)
            if commits_made == 0:
                self.result.error = "Aider produced no changes (no commits made)."
                self.result.error_type = "deterministic"
                return self.result

            self.result.commit_sha = _git_head_sha(self.repo_dir)
            self.result.plan_summary = (
                f"Aider made {commits_made} commit(s) using "
                f"{_qualified_model_name(settings.coder_model)}."
            )
            self.result.success = True
            self._log.info(
                "aider.done",
                commits=commits_made,
                input_tokens=usage["input_tokens"],
                output_tokens=usage["output_tokens"],
                cost_usd=f"{usage['cost_usd']:.4f}",
            )
            return self.result

        except Exception as e:
            self.result.error = str(e)
            self.result.error_type = "transient"
            self._log.error("aider.failed", error=str(e))
            return self.result

    def _validate_credentials(self) -> None:
        provider = settings.llm_provider.strip().lower()
        if provider == "gemini" and not settings.gemini_api_key:
            raise RuntimeError("LLM_PROVIDER=gemini but GEMINI_API_KEY is not set.")
        if provider == "anthropic" and not settings.anthropic_api_key:
            raise RuntimeError("LLM_PROVIDER=anthropic but ANTHROPIC_API_KEY is not set.")

    def _create_branch(self) -> str:
        branch = render_branch_name(self.ticket)
        subprocess.run(
            ["git", "checkout", "-b", branch],
            cwd=self.repo_dir,
            check=True,
            timeout=15,
        )
        return branch

    def _exclude_aider_artifacts(self) -> None:
        """
        Aider writes files like .aider.input.history and .aider.*.tags.cache.* into
        the repo root. Some remotes (e.g. GitLab push rules) reject history files,
        so we add local-only ignore rules via .git/info/exclude. This does not
        modify the repository's committed .gitignore.
        """
        exclude_path = self.repo_dir / ".git" / "info" / "exclude"
        try:
            exclude_path.parent.mkdir(parents=True, exist_ok=True)
            existing = exclude_path.read_text() if exclude_path.exists() else ""
            additions = []
            for pattern in (".aider*", ".opencode*"):
                if pattern not in existing:
                    additions.append(pattern)
            if additions:
                with exclude_path.open("a") as fh:
                    if existing and not existing.endswith("\n"):
                        fh.write("\n")
                    fh.write("\n".join(additions) + "\n")
        except Exception as e:
            self._log.warning("aider.exclude_write_failed", error=str(e))

    def _run_aider(self) -> tuple[str, str, int, int]:
        prompt = _build_task_prompt(self.ticket)
        model = _qualified_model_name(settings.coder_model)

        env = os.environ.copy()
        if settings.gemini_api_key:
            env["GEMINI_API_KEY"] = settings.gemini_api_key
        if settings.anthropic_api_key:
            env["ANTHROPIC_API_KEY"] = settings.anthropic_api_key
        env.setdefault("AIDER_ANALYTICS", "false")

        cmd = [
            "aider",
            "--model", model,
            "--yes-always",
            "--no-pretty",
            "--no-stream",
            "--no-check-update",
            "--no-show-model-warnings",
            "--no-gitignore",
            "--no-analytics",
            "--no-auto-commits",  # we commit ourselves using the project's convention
            "--message", prompt,
        ]
        self._log.info("aider.invoke", model=model, cmd_len=len(cmd))

        t0 = time.monotonic()
        try:
            proc = subprocess.run(
                cmd,
                cwd=self.repo_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=settings.agent_timeout_seconds,
                check=False,
            )
            duration_ms = int((time.monotonic() - t0) * 1000)
            return proc.stdout or "", proc.stderr or "", proc.returncode, duration_ms
        except subprocess.TimeoutExpired as e:
            duration_ms = int((time.monotonic() - t0) * 1000)
            stdout = (e.stdout or b"").decode("utf-8", errors="replace") if isinstance(e.stdout, (bytes, bytearray)) else (e.stdout or "")
            stderr = (e.stderr or b"").decode("utf-8", errors="replace") if isinstance(e.stderr, (bytes, bytearray)) else (e.stderr or "")
            stderr += f"\n[Aider timed out after {settings.agent_timeout_seconds}s]"
            return stdout, stderr, 124, duration_ms
