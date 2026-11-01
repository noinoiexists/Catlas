"""IDs and determinism (PLAN §6)."""

from __future__ import annotations

import hashlib
import re
import secrets
import time
import unicodedata
from datetime import datetime, timezone

_QUOTES = str.maketrans(
    {
        "“": '"',
        "”": '"',
        "‘": "'",
        "’": "'",
        "–": "-",
        "—": "-",
    }
)


def sha(s: str) -> str:
    return hashlib.sha256(s.encode()).hexdigest()


def normalize(t: str) -> str:
    t = unicodedata.normalize("NFKC", t)
    t = t.lower()
    t = t.translate(_QUOTES)
    t = re.sub(r"\s+", " ", t)
    return t.strip()


def trace_id(channel: str, document: str, locator: str, parent: str | None, text: str) -> str:
    return "tr_" + sha(f"{channel}\n{document}\n{locator}\n{parent or ''}\n{text}")[:20]


def span_id(trace: str, start: int, end: int) -> str:
    return "sp_" + sha(f"{trace}:{start}:{end}")[:16]


def new_id(prefix: str) -> str:
    return prefix + f"{int(time.time() * 1000):012x}" + secrets.token_hex(4)


def blob_sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def utc_now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
