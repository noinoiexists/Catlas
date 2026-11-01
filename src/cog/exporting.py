"""Markdown export, one file per document (PLAN §16)."""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

from . import ids, projection
from .store import Store

ROLE_LABEL = {
    "self": "You",
    "ai_assistant": "AI",
    "external_human": "External",
    "unknown": "Unknown",
}


def _safe_name(document: str) -> str:
    name = re.sub(r"[^A-Za-z0-9._-]+", "-", document).strip("-")
    # DECISION: drop a trailing .md so "vault:a.md" exports as vault-a.md, not vault-a.md.md.
    return name.removesuffix(".md") or "document"


def _latest(history: list) -> object:
    # `history` is already in A13 order; the last childless trace is the head.
    parents = {trace.parent for trace in history if trace.parent}
    heads = [trace for trace in history if trace.id not in parents]
    return (heads or history)[-1]


def export_md(store: Store, out_dir: Path) -> dict:
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    spans_by_trace: dict[str, list] = defaultdict(list)
    for span in store.iter_spans():
        spans_by_trace[span.trace].append(span)
    for spans in spans_by_trace.values():
        spans.sort(key=lambda span: span.seq)

    documents: dict[str, list] = defaultdict(list)
    for trace in store.iter_traces():
        documents[trace.document].append(trace)

    used: set[str] = set()
    written = 0
    for document in sorted(documents):
        history = sorted(
            documents[document],
            key=lambda trace: (
                trace.expressed_at or "",
                projection.PRECISION_RANK.get(trace.expressed_at_precision, 4),
                trace.id,
            ),
        )
        name = _safe_name(document)
        if name in used:
            name = f"{name}-{ids.sha(document)[:8]}"
        used.add(name)
        target = out / f"{name}.md"

        if all(trace.kind == "chat_message" for trace in history):
            parts = []
            for trace in history:
                date = trace.expressed_at or "undated"
                parts.append(f"**{ROLE_LABEL.get(trace.role, 'Unknown')}** ({date})")
                parts.append("")
                for span in spans_by_trace.get(trace.id, []):
                    parts.append(f"<!-- {span.id} -->")
                    parts.append(span.text)
                    parts.append("")
            target.write_text("\n".join(parts).rstrip() + "\n", encoding="utf-8")
        else:
            latest = _latest(history)
            target.write_text(latest.text.rstrip() + "\n", encoding="utf-8")
        written += 1
    return {"documents": written, "out": str(out)}
