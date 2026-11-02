"""Client for TypeSafe Jev, a "System One" decisions model on OpenRouter (/api/alpha/decisions).

Jev answers typed questions about a `state` instead of writing text: a `choice` question returns
one option with the probability of every option and a confidence, a `noul` question the
probability of "true". It is optional: the default backend is your coding agent.

Setup: create an OpenRouter key with a credit limit and `export OPENROUTER_API_KEY=sk-or-...`.
Never commit the key.
"""

from __future__ import annotations

import json
import os
import random
import threading
import time
from pathlib import Path

import requests

DECISIONS_URL = "https://openrouter.ai/api/alpha/decisions"


class JevError(RuntimeError):
    """A request Jev rejected (not retryable), e.g. input too long (max_tokens_exceeded)."""


class Budget:
    """Thread-safe running total of the API cost with an optional cap; logs every request."""

    def __init__(self, cap: float | None, log_path: Path):
        self.cap, self.total, self.log_path = cap, 0.0, log_path
        self.lock = threading.Lock()
        log_path.parent.mkdir(parents=True, exist_ok=True)

    def add(self, entry: dict) -> None:
        with self.lock:
            self.total += entry.get("cost") or 0.0
            with self.log_path.open("a") as f:
                f.write(json.dumps(entry) + "\n")

    def exhausted(self) -> bool:
        return self.cap is not None and self.total >= self.cap


def require_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise SystemExit("OPENROUTER_API_KEY is not set (needed for the jev backend; "
                         "or set screening.backend: agent in review.yaml)")
    return key


def ask(rid: str, state, questions: dict, model: str, budget: Budget, title: str = "agentic-litreview",
        timeout: int = 300) -> dict:
    """One decisions request with retries; returns {id, model, answers} and logs the request."""
    key = require_key()
    body = {"model": model, "state": state, "questions": questions}
    err = ""
    for attempt in range(8):
        t0 = time.time()
        try:
            r = requests.post(DECISIONS_URL, json=body, timeout=timeout,
                              headers={"Authorization": f"Bearer {key}", "X-Title": title})
        except requests.RequestException as e:
            err = str(e)
        else:
            if r.status_code == 200 and "answers" in r.json():
                data = r.json()
                usage = data.get("usage") or {}
                budget.add({"time": time.strftime("%Y-%m-%dT%H:%M:%S"), "id": rid, "model": data.get("model"),
                            "input_tokens": usage.get("input_tokens"), "output_tokens": usage.get("output_tokens"),
                            "cost": usage.get("cost"), "seconds": round(time.time() - t0, 2)})
                return {"id": rid, "model": data.get("model"), "answers": data["answers"]}
            if r.status_code not in (200, 429, 500, 502, 503, 504, 529):
                raise JevError(f"OpenRouter error HTTP {r.status_code}: {r.text[:500]}")
            err = f"HTTP {r.status_code}: {r.text[:200]}"
        time.sleep(min(60, 2 ** attempt) + random.random())
    raise RuntimeError(f"decisions request failed for {rid}: {err}")
