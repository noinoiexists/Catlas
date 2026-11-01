"""Claude export importer (PLAN §8.3)."""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

from .. import ids
from ..models import Trace
from ..store import Store
from . import conversation_list, read_conversations, save_new_traces


def _iso(value: str | None) -> str | None:
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _message_text(msg: dict) -> str:
    content = msg.get("content")
    parts: list[str] = []
    if isinstance(content, list):
        parts = [
            item.get("text", "")
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        ]
    text = "\n".join(p for p in parts if p)
    if not text:
        text = msg.get("text") or ""
    return text


def import_claude(store: Store, path: Path) -> dict:
    raw, data = read_conversations(Path(path))
    blob = store.put_blob(raw, "json")
    recorded_at = ids.utc_now()
    existing = {t.id for t in store.iter_traces()}

    counts = {"new": 0, "existing": 0, "ignored": {}, "attachments": 0}
    ignored = counts["ignored"]
    new_traces: list[Trace] = []

    for conv in conversation_list(data):
        if not isinstance(conv, dict):
            ignored["bad_conversation"] = ignored.get("bad_conversation", 0) + 1
            continue
        conv_uuid = conv.get("uuid")
        if not conv_uuid:
            ignored["no_uuid"] = ignored.get("no_uuid", 0) + 1
            continue
        document = f"claude:{conv_uuid}"
        uuid_to_tid: dict[str, str] = {}
        previous_tid: str | None = None
        for msg in conv.get("chat_messages") or []:
            if not isinstance(msg, dict):
                ignored["bad_message"] = ignored.get("bad_message", 0) + 1
                continue
            counts["attachments"] += len(msg.get("attachments") or [])
            text = _message_text(msg)
            if not text.strip():
                ignored["empty"] = ignored.get("empty", 0) + 1
                continue
            msg_uuid = msg.get("uuid") or ""
            parent_uuid = msg.get("parent_message_uuid")
            parent_tid = uuid_to_tid.get(parent_uuid) if parent_uuid else None
            if parent_tid is None:
                parent_tid = previous_tid
            sender = msg.get("sender")
            role = (
                "self"
                if sender == "human"
                else "ai_assistant"
                if sender == "assistant"
                else "unknown"  # DECISION: unmapped senders are kept as "unknown".
            )
            precision = "exact" if msg.get("created_at") else "unknown"
            tid = ids.trace_id("claude", document, msg_uuid, parent_tid, text)
            if msg_uuid:
                uuid_to_tid[msg_uuid] = tid
            previous_tid = tid
            if tid in existing:
                counts["existing"] += 1
                continue
            new_traces.append(
                Trace(
                    id=tid,
                    kind="chat_message",
                    channel="claude",
                    document=document,
                    document_title=conv.get("name"),
                    locator=msg_uuid,
                    parent=parent_tid,
                    role=role,
                    on_main_path=True,
                    expressed_at=_iso(msg.get("created_at")),
                    expressed_at_precision=precision,
                    recorded_at=recorded_at,
                    capture_mode="bulk_import",
                    source_blob=blob,
                    text=text,
                )
            )
            counts["new"] += 1

    save_new_traces(store, new_traces, f"import claude: {counts['new']} new traces")
    return counts
