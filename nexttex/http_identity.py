"""Shared HTTP client identity, Retry-After parsing, and bounded downloads."""

from __future__ import annotations

from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Mapping

#: Shared identity for automated arXiv and dictionary requests.
USER_AGENT = "NextTex (https://github.com/dakshitha-a/NextTex)"


def parse_retry_after(
    headers: Mapping[str, str] | None,
    *,
    default: float = 2.0,
    min_wait: float = 0.0,
    max_wait: float | None = None,
) -> float:
    """Parse a numeric or HTTP-date `Retry-After` header into seconds to wait."""
    raw = (headers or {}).get("Retry-After", "")
    wait: float | None = None
    try:
        wait = float(raw)
    except (TypeError, ValueError):
        pass
    if wait is None and raw:
        try:
            when = parsedate_to_datetime(str(raw))
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            wait = (when - datetime.now(timezone.utc)).total_seconds()
        except (TypeError, ValueError, IndexError):
            wait = None
    if wait is None:
        wait = default
    wait = max(min_wait, wait)
    if max_wait is not None:
        wait = min(wait, max_wait)
    return wait


def download_bounded(
    url: str,
    *,
    max_bytes: int,
    timeout: float = 60,
    headers: dict[str, str] | None = None,
    chunk_size: int = 1024 * 1024,
    error_cls: type[Exception] = RuntimeError,
    connect_label: str = "reach host",
    status_label: str = "host",
    not_found_message: str | None = None,
    too_large_message: str | None = None,
) -> bytes:
    """Stream an HTTP GET response into memory while enforcing a hard byte ceiling."""
    import requests

    req_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    try:
        answer = requests.get(url, headers=req_headers, timeout=timeout, stream=True)
    except requests.RequestException as error:
        raise error_cls(f"could not {connect_label}: {error}") from error
    try:
        if not_found_message is not None and answer.status_code == 404:
            raise error_cls(not_found_message)
        if answer.status_code != 200:
            raise error_cls(f"{status_label} answered {answer.status_code}")
        chunks: list[bytes] = []
        total = 0
        try:
            for chunk in answer.iter_content(chunk_size):
                if not chunk:
                    continue
                total += len(chunk)
                if total > max_bytes:
                    raise error_cls(too_large_message or "response exceeded size limit")
                chunks.append(chunk)
        except requests.RequestException as error:
            raise error_cls(f"could not {connect_label}: {error}") from error
        return b"".join(chunks)
    finally:
        close = getattr(answer, "close", None)
        if callable(close):
            close()
