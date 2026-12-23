#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Relay gateway resilience helpers.

Pure standard-library building blocks used by ``relay_server.py`` for:

- timeout / transient-error retry policy
- per-provider sliding-window rate limiting
- gateway counters and token usage statistics
"""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Deque, Dict, Mapping, Optional, Tuple


RETRYABLE_HTTP_STATUSES = frozenset({0, 408, 409, 425, 429, 500, 502, 503, 504})


@dataclass(frozen=True)
class RetryPolicy:
    max_retries: int = 2
    backoff_ms: int = 200
    max_backoff_ms: int = 2000

    @property
    def total_attempts(self) -> int:
        return max(0, int(self.max_retries)) + 1

    def delay_seconds(self, retry_index: int) -> float:
        base = max(0, int(self.backoff_ms)) / 1000.0
        cap = max(0, int(self.max_backoff_ms)) / 1000.0
        if base <= 0:
            return 0.0
        delay = base * (2 ** max(0, int(retry_index)))
        return min(delay, cap)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_retries": max(0, int(self.max_retries)),
            "backoff_ms": max(0, int(self.backoff_ms)),
            "max_backoff_ms": max(0, int(self.max_backoff_ms)),
            "total_attempts": self.total_attempts,
        }


def is_retryable_backend_error(exc: BaseException) -> bool:
    """Return whether a backend exception is worth retrying."""
    explicit = getattr(exc, "retryable", None)
    if explicit is not None:
        return bool(explicit)
    status_code = getattr(exc, "status_code", None)
    if isinstance(status_code, int):
        return status_code in RETRYABLE_HTTP_STATUSES
    message = str(exc).lower()
    tokens = (
        "timeout",
        "timed out",
        "connection reset",
        "connection refused",
        "connection aborted",
        "remote end closed",
        "连接模型后端失败",
        "无法连接模型后端",
        "http 429",
        "http 500",
        "http 502",
        "http 503",
        "http 504",
    )
    return any(token in message for token in tokens)


def normalize_usage(usage: Any) -> Optional[Dict[str, int]]:
    """Normalize OpenAI-compatible token usage fields."""
    if not isinstance(usage, Mapping):
        return None
    prompt = usage.get("prompt_tokens", usage.get("input_tokens"))
    completion = usage.get("completion_tokens", usage.get("output_tokens"))
    total = usage.get("total_tokens")
    try:
        prompt_i = int(prompt) if prompt is not None else 0
        completion_i = int(completion) if completion is not None else 0
        total_i = int(total) if total is not None else prompt_i + completion_i
    except (TypeError, ValueError):
        return None
    if prompt_i == 0 and completion_i == 0 and total_i == 0:
        return None
    return {
        "prompt_tokens": max(0, prompt_i),
        "completion_tokens": max(0, completion_i),
        "total_tokens": max(0, total_i),
    }


def merge_usage(first: Any, second: Any) -> Optional[Dict[str, int]]:
    """Add two usage payloads together, keeping normalized token fields."""
    a = normalize_usage(first)
    b = normalize_usage(second)
    if a is None:
        return b
    if b is None:
        return a
    return {
        "prompt_tokens": a["prompt_tokens"] + b["prompt_tokens"],
        "completion_tokens": a["completion_tokens"] + b["completion_tokens"],
        "total_tokens": a["total_tokens"] + b["total_tokens"],
    }


class RateLimiter:
    """Thread-safe sliding-window limiter (requests per minute)."""

    def __init__(self, limit_per_minute: int = 0, window_seconds: float = 60.0) -> None:
        self.limit = max(0, int(limit_per_minute))
        self.window_seconds = max(0.1, float(window_seconds))
        self._events: Deque[float] = deque()
        self._lock = threading.Lock()

    @property
    def enabled(self) -> bool:
        return self.limit > 0

    def try_acquire(self, now: Optional[float] = None) -> Tuple[bool, float]:
        """Return ``(allowed, retry_after_seconds)`` without blocking."""
        if self.limit <= 0:
            return True, 0.0
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            cutoff = current - self.window_seconds
            while self._events and self._events[0] <= cutoff:
                self._events.popleft()
            if len(self._events) < self.limit:
                self._events.append(current)
                return True, 0.0
            oldest = self._events[0]
            retry_after = max(0.01, self.window_seconds - (current - oldest))
            return False, retry_after

    def snapshot(self, now: Optional[float] = None) -> Dict[str, Any]:
        current = time.monotonic() if now is None else float(now)
        with self._lock:
            cutoff = current - self.window_seconds
            while self._events and self._events[0] <= cutoff:
                self._events.popleft()
            used = len(self._events)
            reset_after = (
                max(0.0, self.window_seconds - (current - self._events[0]))
                if self._events else 0.0
            )
        return {
            "enabled": self.enabled,
            "limit_per_minute": self.limit,
            "used_in_window": used,
            "remaining_in_window": max(0, self.limit - used) if self.enabled else None,
            "reset_after_seconds": round(reset_after, 3),
        }


def _new_provider_stats() -> Dict[str, Any]:
    return {
        "attempts": 0,
        "errors": 0,
        "retries": 0,
        "rate_limited": 0,
        "requests": 0,
        "failures": 0,
        "usage_reports": 0,
        "latency_ms_sum": 0.0,
        "latency_samples": 0,
        "prompt_tokens": 0,
        "completion_tokens": 0,
        "total_tokens": 0,
        "last_error": "",
    }


class GatewayStats:
    """Thread-safe counters for relay requests, retries and token usage."""

    def __init__(self, started_monotonic: Optional[float] = None) -> None:
        self._lock = threading.Lock()
        self._started_monotonic = (
            time.monotonic() if started_monotonic is None else started_monotonic
        )
        self._started_at = datetime.now(timezone.utc).isoformat()
        self._providers: Dict[str, Dict[str, Any]] = {}
        self._requests_total = 0
        self._requests_ok = 0
        self._requests_failed = 0
        self._retries = 0
        self._fallbacks = 0
        self._rate_limited = 0
        self._prompt_tokens = 0
        self._completion_tokens = 0
        self._total_tokens = 0
        self._usage_reports = 0

    def _provider_locked(self, provider: str) -> Dict[str, Any]:
        name = provider or "unknown"
        return self._providers.setdefault(name, _new_provider_stats())

    def record_request(self) -> None:
        with self._lock:
            self._requests_total += 1

    def record_request_ok(self, provider: str = "") -> None:
        with self._lock:
            self._requests_ok += 1
            if provider:
                self._provider_locked(provider)["requests"] += 1

    def record_request_failed(self, provider: str = "") -> None:
        with self._lock:
            self._requests_failed += 1
            if provider:
                self._provider_locked(provider)["failures"] += 1

    def record_attempt(self, provider: str) -> None:
        with self._lock:
            self._provider_locked(provider)["attempts"] += 1

    def record_error(self, provider: str, message: str, status_code: Any = None) -> None:
        with self._lock:
            item = self._provider_locked(provider)
            item["errors"] += 1
            suffix = f" [HTTP {status_code}]" if status_code else ""
            item["last_error"] = (str(message) + suffix)[:500]

    def record_retry(self, provider: str) -> None:
        with self._lock:
            self._retries += 1
            self._provider_locked(provider)["retries"] += 1

    def record_fallback(self) -> None:
        with self._lock:
            self._fallbacks += 1

    def record_rate_limit(self, provider: str) -> None:
        with self._lock:
            self._rate_limited += 1
            self._provider_locked(provider)["rate_limited"] += 1

    def record_latency(self, provider: str, latency_ms: float) -> None:
        with self._lock:
            item = self._provider_locked(provider)
            item["latency_ms_sum"] += max(0.0, float(latency_ms))
            item["latency_samples"] += 1

    def record_usage(self, provider: str, usage: Any) -> None:
        normalized = normalize_usage(usage)
        if normalized is None:
            return
        with self._lock:
            item = self._provider_locked(provider)
            item["usage_reports"] += 1
            item["prompt_tokens"] += normalized["prompt_tokens"]
            item["completion_tokens"] += normalized["completion_tokens"]
            item["total_tokens"] += normalized["total_tokens"]
            self._usage_reports += 1
            self._prompt_tokens += normalized["prompt_tokens"]
            self._completion_tokens += normalized["completion_tokens"]
            self._total_tokens += normalized["total_tokens"]

    def snapshot(self) -> Dict[str, Any]:
        with self._lock:
            providers: Dict[str, Any] = {}
            for name, item in self._providers.items():
                samples = int(item["latency_samples"])
                avg = round(item["latency_ms_sum"] / samples, 2) if samples else 0.0
                providers[name] = {
                    "attempts": item["attempts"],
                    "errors": item["errors"],
                    "retries": item["retries"],
                    "rate_limited": item["rate_limited"],
                    "requests": item["requests"],
                    "failures": item["failures"],
                    "avg_latency_ms": avg,
                    "usage_reports": item["usage_reports"],
                    "prompt_tokens": item["prompt_tokens"],
                    "completion_tokens": item["completion_tokens"],
                    "total_tokens": item["total_tokens"],
                    "last_error": item["last_error"],
                }
            return {
                "started_at": self._started_at,
                "uptime_seconds": round(max(0.0, time.monotonic() - self._started_monotonic), 3),
                "requests": {
                    "total": self._requests_total,
                    "ok": self._requests_ok,
                    "failed": self._requests_failed,
                },
                "retries": self._retries,
                "fallbacks": self._fallbacks,
                "rate_limited": self._rate_limited,
                "tokens": {
                    "prompt_tokens": self._prompt_tokens,
                    "completion_tokens": self._completion_tokens,
                    "total_tokens": self._total_tokens,
                    "usage_reports": self._usage_reports,
                },
                "providers": providers,
            }