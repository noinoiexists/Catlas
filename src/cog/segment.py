"""Deterministic segmenter `seg1` (PLAN §8.1). Frozen: do not change behaviour."""

from __future__ import annotations

import re

from . import ids
from .models import Role, Span, Trace

SEGMENTER = "seg1"
MERGE_LIMIT = 900
SPLIT_THRESHOLD = 1800
SPLIT_TARGET = 1200


def _line_spans(text: str):
    pos = 0
    for line in text.splitlines(keepends=True):
        yield pos, line
        pos += len(line)


def _blocks(text: str) -> list[tuple[int, int]]:
    """Split on runs of blank lines, never inside ``` fences."""
    blocks: list[tuple[int, int]] = []
    start: int | None = None
    last_end = 0
    in_fence = False
    for pos, line in _line_spans(text):
        stripped = line.strip()
        is_fence = stripped.startswith("```")
        if stripped == "" and not in_fence:
            if start is not None:
                blocks.append((start, last_end))
                start = None
            continue
        if start is None:
            start = pos
        last_end = pos + len(line)
        if is_fence:
            in_fence = not in_fence
    if start is not None and last_end > start:
        blocks.append((start, last_end))
    return blocks


def _block_author(block_text: str, base_author: str) -> str:
    lines = [ln for ln in block_text.splitlines() if ln.strip()]
    if lines and all(ln.lstrip().startswith(">") for ln in lines):
        return "external_human"
    return base_author


def _merge(authored: list[tuple[int, int, str]]) -> list[tuple[int, int, str]]:
    merged: list[tuple[int, int, str]] = []
    for start, end, author in authored:
        if merged and merged[-1][2] == author and (end - merged[-1][0]) <= MERGE_LIMIT:
            merged[-1] = (merged[-1][0], end, author)
        else:
            merged.append((start, end, author))
    return merged


_BOUNDARY = re.compile(r"\. |\? |! |\n")


def _split_long(text: str, start: int, end: int) -> list[tuple[int, int]]:
    if end - start <= SPLIT_THRESHOLD:
        return [(start, end)]
    out: list[tuple[int, int]] = []
    cur = start
    while end - cur > SPLIT_THRESHOLD:
        chunk = text[cur:end]
        boundaries = [m.end() for m in _BOUNDARY.finditer(chunk)]
        if not boundaries:
            # DECISION: no acceptable boundary in the remainder — leave it whole.
            break
        best = min(boundaries, key=lambda b: (abs(b - SPLIT_TARGET), -b))
        out.append((cur, cur + best))
        cur += best
    out.append((cur, end))
    return out


def _trim(text: str, start: int, end: int) -> tuple[int, int]:
    seg = text[start:end]
    lead = len(seg) - len(seg.lstrip())
    trail = len(seg) - len(seg.rstrip())
    new_start = start + lead
    new_end = max(new_start, end - trail)
    return new_start, new_end


def segment(text: str, base_author: str) -> list[tuple[int, int, str]]:
    authored = [
        (s, e, _block_author(text[s:e], base_author)) for s, e in _blocks(text)
    ]
    spans: list[tuple[int, int, str]] = []
    for start, end, author in _merge(authored):
        for s2, e2 in _split_long(text, start, end):
            s3, e3 = _trim(text, s2, e2)
            if s3 < e3:
                spans.append((s3, e3, author))
    return spans


def spans_for_trace(trace: Trace) -> list[Span]:
    out: list[Span] = []
    for seq, (start, end, author) in enumerate(segment(trace.text, trace.role)):
        text = trace.text[start:end]
        out.append(
            Span(
                id=ids.span_id(trace.id, start, end),
                trace=trace.id,
                document=trace.document,
                seq=seq,
                start=start,
                end=end,
                text=text,
                author=author,  # type: ignore[arg-type]
                text_sha=ids.sha(ids.normalize(text)),
            )
        )
    return out
