"""ChatGPT export importer (PLAN §8.2)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .. import ids
from ..models import Trace
from ..store import Store
from . import conversation_list, read_conversations, save_new_traces


def _iso_unix(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _join_parts(parts: list) -> str:
    out = []
    for part in parts:
        if isinstance(part, str):
            out.append(part)
        elif isinstance(part, dict):
            out.append(f"[non-text content: {part.get('content_type') or 'attachment'}]")
        else:
            out.append(str(part))
    return "\n".join(out)


def _depths(mapping: dict) -> dict[str, int]:
    """Distance from the root, computed iteratively (real exports can be deep)."""
    depths: dict[str, int] = {}
    for start in mapping:
        if start in depths:
            continue
        path: list[str] = []
        seen: set[str] = set()
        current = start
        while current and current in mapping and current not in depths and current not in seen:
            seen.add(current)
            path.append(current)
            current = (mapping[current] or {}).get("parent")
        base = depths[current] if current in depths else -1
        for nid in reversed(path):
            base += 1
            depths[nid] = base
    return depths


def import_chatgpt(store: Store, path: Path) -> dict:
    raw, data = read_conversations(Path(path))
    blob = store.put_blob(raw, "json")
    recorded_at = ids.utc_now()
    existing = {t.id for t in store.iter_traces()}

    counts = {"new": 0, "existing": 0, "ignored": {}}
    ignored = counts["ignored"]
    new_traces: list[Trace] = []

    def ignore(reason: str) -> None:
        ignored[reason] = ignored.get(reason, 0) + 1

    for conv in conversation_list(data):
        if not isinstance(conv, dict):
            ignore("bad_conversation")
            continue
        conv_id = conv.get("conversation_id") or conv.get("id")
        mapping = conv.get("mapping")
        if not conv_id or not isinstance(mapping, dict):
            ignore("no_mapping")
            continue
        title = conv.get("title")
        document = f"chatgpt:{conv_id}"
        main_path: set[str] = set()
        node = conv.get("current_node")
        guard: set[str] = set()
        while node and node in mapping and node not in guard:
            guard.add(node)
            main_path.add(node)
            node = (mapping[node] or {}).get("parent")

        depths = _depths(mapping)
        order = {nid: i for i, nid in enumerate(mapping)}
        kept_trace: dict[str, str] = {}  # node id -> trace id, for nodes that produced a trace

        for nid in sorted(mapping, key=lambda n: (depths[n], order[n])):
            node_obj = mapping[nid] or {}
            message = node_obj.get("message")
            if not isinstance(message, dict):
                ignore("no_message")
                continue
            # Real exports put the role under message.author.role; older exports and our
            # fixture use a top-level role. Support both (§8.2 says "role", not its path).
            author = message.get("author")
            role = (author.get("role") if isinstance(author, dict) else None) or message.get("role")
            if role in ("system", "tool"):
                ignore(f"role:{role}")
                continue
            metadata = message.get("metadata") or {}
            if metadata.get("is_visually_hidden_from_conversation"):
                ignore("hidden")
                continue
            content = message.get("content") or {}
            content_type = content.get("content_type")
            if content_type not in ("text", "multimodal_text"):
                ignore(f"content_type:{content_type}")
                continue
            text = _join_parts(content.get("parts") or [])
            if not text.strip():
                ignore("empty")
                continue

            # nearest kept ancestor
            parent_tid = None
            ancestor = node_obj.get("parent")
            seen: set[str] = set()
            while ancestor and ancestor not in seen:
                seen.add(ancestor)
                if ancestor in kept_trace:
                    parent_tid = kept_trace[ancestor]
                    break
                ancestor = (mapping.get(ancestor) or {}).get("parent")

            if role == "user":
                mapped_role = "self"
            elif role == "assistant":
                mapped_role = "ai_assistant"
            else:
                mapped_role = "unknown"  # DECISION: unmapped roles are kept as "unknown".
            create_time = message.get("create_time")
            if create_time is not None:
                expressed_at, precision = _iso_unix(create_time), "exact"
            elif conv.get("create_time") is not None:
                expressed_at, precision = _iso_unix(conv["create_time"]), "approx"
            else:
                expressed_at, precision = None, "unknown"

            tid = ids.trace_id("chatgpt", document, nid, parent_tid, text)
            kept_trace[nid] = tid
            if tid in existing:
                counts["existing"] += 1
                continue
            new_traces.append(
                Trace(
                    id=tid,
                    kind="chat_message",
                    channel="chatgpt",
                    document=document,
                    document_title=title,
                    locator=nid,
                    parent=parent_tid,
                    role=mapped_role,
                    on_main_path=nid in main_path,
                    expressed_at=expressed_at,
                    expressed_at_precision=precision,
                    recorded_at=recorded_at,
                    capture_mode="bulk_import",
                    source_blob=blob,
                    text=text,
                )
            )
            counts["new"] += 1

    save_new_traces(store, new_traces, f"import chatgpt: {counts['new']} new traces")
    return counts
