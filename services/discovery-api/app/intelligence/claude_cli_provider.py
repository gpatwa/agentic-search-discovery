"""Intent provider that asks Claude through the local `claude` command-line tool (the user's subscription).

Offline evaluation use only. Nothing builds it from settings, and serving never calls a model. It is a model call
that sends the redacted query text to Anthropic and uses subscription allowance, so the evaluation scripts require
`--confirm-live` for it.

Safety properties (all covered by tests with a fake runner):
- The query passes `IntelligenceSafetyPolicy.inspect` first; anything but ALLOW means nothing is sent.
- The CLI runs with every tool disabled, no settings sources, no slash commands and no session persistence, in an
  empty temporary directory, so the model cannot read files, run commands or load project instructions.
- The query is sent on stdin as quoted JSON data; the instructions are the system prompt.
- The reply goes through the same two-field contract, guardrail and rebuild as every other provider.
- Hard cap on calls per process; errors carry a short reason and never the query, the reply or stderr.
"""
from __future__ import annotations

import json
import os
import subprocess
import tempfile
from collections.abc import Callable
from typing import Any

from app.intelligence.chat_provider import (
    DEFAULT_DOMAIN,
    ChatBudgetExceeded,
    ChatProviderError,
    ChatRefused,
    build_system_prompt,
    intent_from_model_text,
)
from app.intelligence.safety import IntelligenceSafetyPolicy, SafetyDisposition

Runner = Callable[[list[str], str, float], "subprocess.CompletedProcess[str]"]


def _run(command: list[str], stdin: str, timeout: float) -> "subprocess.CompletedProcess[str]":
    with tempfile.TemporaryDirectory() as workdir:
        env = {key: value for key, value in os.environ.items() if key in {"PATH", "HOME", "USER", "LANG", "TMPDIR"}}
        return subprocess.run(  # noqa: S603 - fixed argument list, no shell
            command, input=stdin, capture_output=True, text=True, timeout=timeout, cwd=workdir, env=env, check=False
        )


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else ""
        stripped = stripped.rsplit("```", 1)[0]
    return stripped.strip()


class ClaudeCliQueryUnderstandingProvider:
    is_billable = True  # uses subscription allowance

    def __init__(
        self,
        model: str = "haiku",
        *,
        executable: str = "claude",
        safety: IntelligenceSafetyPolicy | None = None,
        domain: str = DEFAULT_DOMAIN,
        max_requests: int = 1000,
        timeout: float = 90.0,
        runner: Runner = _run,
    ) -> None:
        if not model.strip() or any(not c.isalnum() and c not in "-._" for c in model):
            raise ValueError("model must be a short alias or id")
        if max_requests <= 0 or timeout <= 0:
            raise ValueError("caps and timeout must be positive")
        if not domain.strip() or len(domain) > 80 or any(not c.isprintable() for c in domain):
            raise ValueError("domain must be a short printable phrase")
        self.model = model
        self.safety = safety or IntelligenceSafetyPolicy()
        slug = "default" if domain == DEFAULT_DOMAIN else "-".join(domain.lower().split())
        self.cache_name = f"claude-cli:{model}:intent-chat-v1:{slug}"
        self._command = [
            executable, "-p", "--model", model, "--tools", "", "--system-prompt", build_system_prompt(domain),
            "--setting-sources", "", "--no-session-persistence", "--disable-slash-commands", "--output-format", "json",
        ]
        self._max_requests = max_requests
        self._timeout = timeout
        self._runner = runner
        self.requests_sent = 0
        self.list_cost_usd = 0.0  # what the same calls would cost at list price; informational under a subscription

    def __repr__(self) -> str:
        return f"ClaudeCliQueryUnderstandingProvider(model={self.model!r})"

    def generate(self, raw_query: str) -> object:
        decision = self.safety.inspect(raw_query, field_name="query")
        if decision.disposition is not SafetyDisposition.ALLOW:
            raise ChatRefused(f"query not sent ({decision.reason})")
        if self.requests_sent + 1 > self._max_requests:
            raise ChatBudgetExceeded(f"request cap of {self._max_requests} reached")
        self.requests_sent += 1
        try:
            done = self._runner(self._command, json.dumps({"query": decision.redacted_text}), self._timeout)
        except subprocess.TimeoutExpired as exc:
            raise ChatProviderError("claude command timed out") from exc
        except OSError as exc:
            raise ChatProviderError("claude command could not be started") from exc
        if done.returncode != 0:
            raise ChatProviderError(f"claude command failed (exit {done.returncode})")
        try:
            envelope: Any = json.loads(done.stdout)
            result = envelope["result"]
            cost = envelope.get("total_cost_usd", 0.0)
        except (ValueError, KeyError, TypeError) as exc:
            raise ChatProviderError("claude command output was not in the expected shape") from exc
        if envelope.get("is_error") or not isinstance(result, str):
            raise ChatProviderError("claude command reported an error")
        if isinstance(cost, (int, float)):
            self.list_cost_usd += float(cost)
        return intent_from_model_text(self.safety, raw_query, _strip_fence(result))

    def close(self) -> None:
        return None
