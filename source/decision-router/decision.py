"""Decision API HTTP transport: Jev (TypeSafe System One), direct or via OpenRouter, or any API of the same shape. Stdlib only, no Hermes imports.

Adapted from okjpg/jev-hermes-router jev.py (MIT, Copyright (c) 2026 Bruno Okamoto).
``fetch`` is injectable so tests run offline. Errors never carry the response body or the key, only a stage code.
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable

USER_AGENT = "decision-router/0.5 (+hermes plugin)"
QUESTION_TYPES = {"noul", "choice", "score"}
ROUTES = {  # (url, model). Pinned version: jev-1.14 misread "use model X" requests that 1.16 gets right
    "typesafe": ("https://api.typesafe.ai/v1/systemone", "jev-1.16.0"),
    "openrouter": ("https://openrouter.ai/api/v1/decisions", "typesafe/jev-1.16"),
}
KEY_ENV = {"typesafe": "TYPESAFE_API_KEY", "openrouter": "OPENROUTER_API_KEY"}


class DecisionError(RuntimeError):
    """Sanitized failure: stage + HTTP status, never the body."""

    def __init__(self, stage: str, status: int | None = None):
        super().__init__(stage)
        self.stage, self.status = stage, status

    def reason(self) -> str:
        return f"{self.stage} {self.status}" if self.status else self.stage


@dataclass
class DecisionResult:
    answers: dict
    usage: dict
    ms: int


def _default_fetch(url: str, body: bytes, headers: dict, timeout: float) -> tuple[int, bytes]:
    req = urllib.request.Request(url, data=body, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, resp.read()
    except urllib.error.HTTPError as exc:
        return exc.code, b""


def _validate_questions(questions: dict) -> None:
    if not isinstance(questions, dict) or not questions:
        raise DecisionError("invalid_questions")
    for q in questions.values():
        if not isinstance(q, dict) or q.get("type") not in QUESTION_TYPES or not q.get("instructions"):
            raise DecisionError("invalid_questions")


def _validate_answers(answers: Any, questions: dict) -> None:
    if not isinstance(answers, dict) or set(answers) != set(questions):
        raise DecisionError("answer_key_mismatch")
    for qid, a in answers.items():
        t = questions[qid]["type"]
        if not isinstance(a, dict) or a.get("type") != t:
            raise DecisionError("answer_type_mismatch")
        if t == "noul" and not (isinstance(a.get("noul"), (int, float)) and 0 <= a["noul"] <= 1):
            raise DecisionError("answer_invalid")
        if t in {"choice", "score"} and not isinstance(a.get("probabilities"), dict):
            raise DecisionError("answer_invalid")
        if t == "choice" and not a["probabilities"] or t == "score" and not isinstance(a.get("score"), (int, float)):
            raise DecisionError("answer_invalid")


def ask(state: Any, questions: dict, *, key: str, route: str = "typesafe", timeout: float = 1.5,
        fetch: Callable[..., tuple[int, bytes]] = _default_fetch, url: str = "", model: str = "") -> DecisionResult:
    """One call, several independent questions about the same ``state``. No retry: the timeout is the budget."""
    _validate_questions(questions)
    if route not in ROUTES:
        raise DecisionError("unknown_route")
    if not key:
        raise DecisionError("missing_key")
    url, model = url or ROUTES[route][0], model or ROUTES[route][1]
    body = json.dumps({"state": state, "model": model, "questions": questions}).encode()
    headers = {"Authorization": "Bearer " + key, "Content-Type": "application/json", "User-Agent": USER_AGENT}
    t0 = time.perf_counter()
    try:
        status, raw = fetch(url, body, headers, timeout)
    except (urllib.error.URLError, TimeoutError, OSError):
        raise DecisionError("timeout_or_transport") from None
    ms = round((time.perf_counter() - t0) * 1000)
    if status != 200:
        raise DecisionError("http_error", status)
    try:
        data = json.loads(raw)
    except ValueError:
        raise DecisionError("invalid_json") from None
    if not isinstance(data, dict):
        raise DecisionError("answer_invalid")
    _validate_answers(data.get("answers"), questions)
    usage: dict = data["usage"] if isinstance(data.get("usage"), dict) else {}
    return DecisionResult(answers=data["answers"], usage={"model": data.get("model"), **usage}, ms=ms)
