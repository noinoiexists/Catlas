"""Obsidian vault importer (PLAN §8.4)."""

from __future__ import annotations

import re
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import yaml

from .. import ids
from ..models import Trace
from ..store import Store
from . import save_new_traces

EXCLUDED_DIRS = {"_generated", ".obsidian", ".trash"}
_FRONTMATTER = re.compile(r"^---[ \t]*\n(.*?)\n---[ \t]*(?:\n|$)", re.S)
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _read_text(path: Path) -> str:
    return path.read_bytes().decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


def _frontmatter(text: str) -> dict:
    match = _FRONTMATTER.match(text)
    if not match:
        return {}
    try:
        loaded = yaml.safe_load(match.group(1))
    except yaml.YAMLError:
        return {}
    return loaded if isinstance(loaded, dict) else {}


def _mtime(path: Path) -> tuple[str, float]:
    raw = path.stat().st_mtime
    return (
        datetime.fromtimestamp(raw, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        raw,
    )


def _frontmatter_day(text: str) -> str | None:
    meta = _frontmatter(text)
    value = meta.get("created", meta.get("date"))
    if value is None:
        return None
    day = str(value)[:10]
    return f"{day}T00:00:00Z" if _DAY.match(day) else None


def _latest(history: list[Trace]) -> Trace | None:
    """The trace for a document that no other trace names as parent."""
    if not history:
        return None
    parents = {t.parent for t in history if t.parent}
    heads = [t for t in history if t.id not in parents]
    return (heads or history)[-1]


def import_vault(store: Store, vault: Path) -> dict:
    vault = Path(vault)
    recorded_at = ids.utc_now()
    history: dict[str, list[Trace]] = defaultdict(list)
    for trace in store.iter_traces():
        history[trace.document].append(trace)

    counts = {"new": 0, "unchanged": 0, "ignored": {}}
    ignored = counts["ignored"]
    new_traces: list[Trace] = []

    for path in sorted(vault.rglob("*.md")):
        rel = path.relative_to(vault).as_posix()
        if any(part in EXCLUDED_DIRS for part in Path(rel).parts[:-1]):
            continue
        try:
            text = _read_text(path)
        except (UnicodeDecodeError, OSError):
            ignored["unreadable"] = ignored.get("unreadable", 0) + 1
            continue
        document = f"vault:{rel}"
        prior = history.get(document, [])
        latest = _latest(prior)
        if latest is not None and latest.text == text:
            counts["unchanged"] += 1
            continue

        mtime_iso, mtime_raw = _mtime(path)
        meta: dict = {"mtime": mtime_raw}
        if not prior:
            day = _frontmatter_day(text)
            if day is not None:
                expressed_at, precision = day, "day"
            else:
                expressed_at, precision = mtime_iso, "approx"
                meta["initial_backfill"] = True
        else:
            # A15: mtime records a file touch, not a thought.
            expressed_at, precision = mtime_iso, "approx"
        repeat = next((trace.id for trace in reversed(prior) if trace.text == text), None)
        if repeat is not None:
            meta["repeat_of"] = repeat

        kind = "self_report" if rel.split("/", 1)[0] == "self" else "note_revision"
        parent = latest.id if latest is not None else None
        tid = ids.trace_id("vault", document, rel, parent, text)
        new_traces.append(
            Trace(
                id=tid,
                kind=kind,
                channel="vault",
                document=document,
                document_title=path.stem,
                locator=rel,
                parent=parent,
                role="self",
                expressed_at=expressed_at,
                expressed_at_precision=precision,
                recorded_at=recorded_at,
                capture_mode="deliberate",
                text=text,
                meta=meta,
            )
        )
        counts["new"] += 1

    save_new_traces(store, new_traces, f"import vault: {counts['new']} new revisions")
    return counts
