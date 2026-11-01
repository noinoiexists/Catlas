"""Shared importer helpers."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from ..models import Trace
from ..segment import spans_for_trace
from ..store import Store


def read_conversations(path: Path) -> tuple[bytes, object]:
    """Return (raw conversations.json bytes, parsed JSON) for a .zip or .json export."""
    path = Path(path)
    if path.suffix.lower() == ".zip":
        with zipfile.ZipFile(path) as zf:
            names = sorted(
                n for n in zf.namelist() if n.split("/")[-1] == "conversations.json"
            )
            if not names:
                raise ValueError(f"no conversations.json inside {path}")
            raw = zf.read(names[0])
    else:
        raw = path.read_bytes()
    return raw, json.loads(raw)


def conversation_list(data: object) -> list:
    if isinstance(data, list):
        return data
    if isinstance(data, dict) and isinstance(data.get("conversations"), list):
        return data["conversations"]
    return []


def save_new_traces(store: Store, traces: list[Trace], message: str) -> list:
    """Append traces + their spans, keep the index current, commit. Returns spans."""
    if not traces:
        store.commit(message)
        return []
    store.append("traces", traces)
    spans = []
    for trace in traces:
        spans.extend(spans_for_trace(trace))
    if spans:
        store.append("spans", spans)
    # DECISION: projection.ingest is a no-op stub until step 3; writers call it per §7.
    try:
        from .. import projection

        projection.ingest(traces + spans)
    except ImportError:
        pass
    store.commit(message)
    return spans
