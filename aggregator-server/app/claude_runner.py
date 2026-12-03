"""The only place that talks to Claude.

Runs the official, unmodified Claude Code CLI in print mode with your subscription
(CLAUDE_CODE_OAUTH_TOKEN). All built-in tools are disabled: Claude only reads the
text we pass on stdin and returns JSON matching a schema. Swapping to an API key
later means changing only this file.
"""

import json
import os
import shutil
import subprocess
from pathlib import Path

SANDBOX_DIR = Path(os.environ.get("CLAUDE_SANDBOX_DIR", Path.home() / "claude-sandbox"))
TIMEOUT_SECONDS = int(os.environ.get("CLAUDE_TIMEOUT_SECONDS", "300"))

_LIMIT_MARKERS = ("usage limit", "rate limit", "limit reached", "limit will reset", "rate_limit")


class ClaudeError(RuntimeError):
    pass


class ClaudeRateLimited(ClaudeError):
    """Subscription usage window exhausted; retry later without counting an attempt."""


# Set by app.usage: called with (purpose, model, cli_json) after every call that reports usage.
usage_hook = None


def _looks_rate_limited(text: str) -> bool:
    lowered = text.lower()
    return any(marker in lowered for marker in _LIMIT_MARKERS)


def run_structured(*, system_prompt: str, content: str, schema: dict, model: str, purpose: str = "other") -> dict:
    claude = shutil.which("claude")
    if not claude:
        raise ClaudeError("claude CLI not found on PATH")
    SANDBOX_DIR.mkdir(parents=True, exist_ok=True)
    # One line: some launchers (e.g. a .cmd wrapper on Windows) cut arguments at the first newline.
    system_prompt = " ".join(line.strip() for line in system_prompt.splitlines() if line.strip())

    cmd = [
        claude,
        "-p",
        "Analyse the content provided on stdin and respond with the required JSON.",
        "--model", model,
        "--output-format", "json",
        "--json-schema", json.dumps(schema),
        "--system-prompt", system_prompt,
        "--tools", "",
        "--no-session-persistence",
        "--max-turns", "5",
    ]
    try:
        proc = subprocess.run(
            cmd,
            input=content,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=TIMEOUT_SECONDS,
            cwd=SANDBOX_DIR,
        )
    except subprocess.TimeoutExpired as exc:
        raise ClaudeError(f"claude timed out after {TIMEOUT_SECONDS}s") from exc

    stdout, stderr = proc.stdout.strip(), proc.stderr.strip()
    try:
        data = json.loads(stdout) if stdout else {}
    except json.JSONDecodeError:
        data = {}

    if usage_hook is not None and isinstance(data, dict) and data.get("usage"):
        usage_hook(purpose, model, data)

    if isinstance(data, dict) and not data.get("is_error") and data.get("structured_output") is not None:
        return data["structured_output"]

    detail = (data.get("result") if isinstance(data, dict) else None) or stderr or stdout or f"exit code {proc.returncode}"
    detail = str(detail)[:2000]
    if _looks_rate_limited(detail):
        raise ClaudeRateLimited(detail)
    raise ClaudeError(detail)
