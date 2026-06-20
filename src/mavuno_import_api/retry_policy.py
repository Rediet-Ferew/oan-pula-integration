from __future__ import annotations

import re


_TRANSIENT_ERROR_PATTERNS = [
    r"connection reset by peer",
    r"connection aborted",
    r"connection refused",
    r"connection timed out",
    r"connection timeout",
    r"read timed out",
    r"timed out",
    r"temporary failure in name resolution",
    r"name or service not known",
    r"remote end closed connection",
    r"service unavailable",
    r"too many requests",
    r"bad gateway",
    r"gateway timeout",
    r"http error (429|500|502|503|504)",
    r"server disconnected",
    r"network is unreachable",
    r"cannot assign requested address",
]


def is_retryable_error(error: Exception | str) -> bool:
    message = str(error).strip().lower()
    if not message:
        return False
    return any(re.search(pattern, message) for pattern in _TRANSIENT_ERROR_PATTERNS)


def retry_delay_seconds(*, retry_count: int, base_seconds: int, max_seconds: int) -> int:
    base_seconds = max(1, base_seconds)
    max_seconds = max(base_seconds, max_seconds)
    multiplier = 2 ** max(0, retry_count - 1)
    return min(base_seconds * multiplier, max_seconds)
