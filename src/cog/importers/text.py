"""Plain-text document import (PLAN §8.5)."""

from __future__ import annotations

from pathlib import Path

from .. import ids
from ..models import Trace
from ..store import Store
from . import save_new_traces


def import_text(
    store: Store,
    path: Path,
    channel: str,
    title: str | None = None,
    date: str | None = None,
    author: str = "self",
    refers_to: str | None = None,
) -> dict:
    path = Path(path)
    data = path.read_bytes()
    ext = path.suffix.lstrip(".") or "txt"
    blob = store.put_blob(data, ext)
    document = f"import:{blob}"
    text = data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    trace = Trace(
        id=ids.trace_id(channel, document, "", None, text),
        kind="document",
        channel=channel,
        document=document,
        document_title=title,
        locator="",
        role=author,  # type: ignore[arg-type]
        expressed_at=f"{date}T00:00:00Z" if date else None,
        expressed_at_precision="day" if date else "unknown",
        refers_to_time=refers_to,
        recorded_at=ids.utc_now(),
        capture_mode="deliberate",
        source_blob=blob,
        text=text,
    )
    existing = {t.id for t in store.iter_traces()}
    if trace.id in existing:
        store.commit("import text: already present")
        return {"new": 0, "existing": 1}
    save_new_traces(store, [trace], "import text: 1 new trace")
    return {"new": 1, "existing": 0}


def add_fragment(
    store: Store,
    text: str,
    self_report: bool = False,
    refers_to: str | None = None,
) -> dict:
    """`cog add "TEXT"` (§8.5): a CLI fragment or a dated self-report."""
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    # Spec §8.5: compute the id with document="cli" first, then set document=cli:<id>.
    tid = ids.trace_id("cli", "cli", "", None, text)
    trace = Trace(
        id=tid,
        kind="self_report" if self_report else "fragment",
        channel="cli",
        document=f"cli:{tid}",
        locator="",
        role="self",
        expressed_at=ids.utc_now(),
        expressed_at_precision="exact",
        refers_to_time=refers_to,
        recorded_at=ids.utc_now(),
        capture_mode="deliberate",
        text=text,
    )
    existing = {t.id for t in store.iter_traces()}
    if tid in existing:
        store.commit("cog add: already present")
        return {"new": 0, "existing": 1}
    save_new_traces(store, [trace], "cog add: 1 new fragment")
    return {"new": 1, "existing": 0}
