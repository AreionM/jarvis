"""Shared bits for the cloud engines: key lookup and a plain HTTP call that gives short errors."""

from __future__ import annotations

from collections.abc import Iterator

import httpx
import numpy as np

from .. import creds
from . import TTSError

SAMPLE_RATE = 24000


def pcm16_to_float(data: bytes) -> np.ndarray:
    return np.frombuffer(data[: len(data) // 2 * 2], dtype="<i2").astype(np.float32) / 32768.0


def key_problem(key_name: str, service: str) -> str | None:
    try:
        if creds.is_set(key_name):
            return None
    except Exception:  # no usable keyring
        pass
    return f"No {service} key. Run `uv run jarvis keys`."


def _reason(r: httpx.Response) -> str:
    """The service's own short explanation (e.g. "paid plan required"), if it sent one."""
    try:
        detail = r.json().get("detail", r.json())
    except (ValueError, AttributeError):
        return ""
    text = detail.get("message") or detail.get("status") if isinstance(detail, dict) else detail
    return " ".join(str(text).split())[:160] if isinstance(text, str) else ""


def _check(r: httpx.Response, service: str) -> None:
    if r.status_code in (401, 403):
        raise TTSError(f"{service} refused the key.")
    if r.status_code == 429:
        raise TTSError(f"{service} says I'm out of quota or going too fast.")
    if r.status_code >= 400:
        why = _reason(r)
        raise TTSError(f"{service} returned an error ({r.status_code}){': ' + why if why else ''}.")


def stream_post(url: str, service: str, timeout_s: float, **kwargs) -> Iterator[bytes]:
    """POST and yield the body as it arrives, in whole 16-bit samples. Errors are TTSError."""
    carry = b""
    try:
        with httpx.stream("POST", url, timeout=httpx.Timeout(timeout_s, connect=2.5), **kwargs) as r:
            if r.status_code >= 400:
                r.read()
                _check(r, service)
            for data in r.iter_bytes(4800):  # 0.1 s at 24 kHz
                data = carry + data
                cut = len(data) // 2 * 2
                carry = data[cut:]
                if cut:
                    yield data[:cut]
    except httpx.HTTPError as e:
        raise TTSError(f"I can't reach {service}.") from e


def post(url: str, service: str, timeout_s: float, **kwargs) -> bytes:
    try:
        r = httpx.post(url, timeout=httpx.Timeout(timeout_s, connect=2.5), **kwargs)
    except httpx.HTTPError as e:
        raise TTSError(f"I can't reach {service}.") from e
    _check(r, service)
    return r.content
