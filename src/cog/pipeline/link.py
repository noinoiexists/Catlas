"""Link agent: relations between new spans and earlier ones (PLAN §13.2)."""

from __future__ import annotations

import sqlite3

from pydantic import BaseModel, ConfigDict

from .. import ids
from ..models import AgentRef, Assertion, Evidence
from ..search import search


class _DTO(BaseModel):
    model_config = ConfigDict(extra="ignore")


class RelationProposal(_DTO):
    new_span_id: str
    earlier_span_id: str
    relation: str
    subtype: str | None = None
    grade: str = "inferred"
    quote_new: str = ""
    quote_earlier: str = ""
    gloss: str | None = None
    confidence: float | None = None


class LinkResult(_DTO):
    relations: list[RelationProposal] = []


def candidate_pairs(store, group: list[dict], judged: set[tuple[str, str]], cap: int = 10) -> list[tuple[str, str]]:
    pairs: list[tuple[str, str]] = []
    for span in group:
        result = search(
            query=span["text"],
            mode="hybrid",
            author="self",
            before=span["first_seen_at"],
            exclude_documents=[span["document"]],
            diversify=True,
            limit=8,
        )
        taken = 0
        for item in result["results"]:
            pair = (span["id"], item["span_id"])
            if pair in judged or (pair[1], pair[0]) in judged or pair in pairs:
                continue
            pairs.append(pair)
            taken += 1
            if taken == 4 or len(pairs) == cap:
                break
        if len(pairs) == cap:
            break
    return pairs


def segment_meta(store, pairs: list[tuple[str, str]]) -> dict[str, dict]:
    wanted = {sid for pair in pairs for sid in pair}
    conn = sqlite3.connect(store.home / "derived" / "index.sqlite")
    conn.row_factory = sqlite3.Row
    try:
        rows = []
        for sid in sorted(wanted):
            row = conn.execute(
                "SELECT s.id, s.text, s.first_seen_at, t.document_title"
                " FROM spans s JOIN traces t ON t.id = s.trace WHERE s.id = ?",
                (sid,),
            ).fetchone()
            if row:
                rows.append(dict(row))
    finally:
        conn.close()
    return {row["id"]: row for row in rows}


def _segment_line(meta: dict) -> str:
    date = (meta.get("first_seen_at") or "undated")[:10]
    title = meta.get("document_title") or ""
    text = (meta.get("text") or "")[:900]
    return f"[{meta['id']}] ({date}, {title}) {text}"


def build_user_message(group: list[dict], pairs: list[tuple[str, str]], meta: dict[str, dict]) -> str:
    earlier_ids = []
    for _, earlier in pairs:
        if earlier not in earlier_ids:
            earlier_ids.append(earlier)
    lines = ["NEW SEGMENTS"]
    lines.extend(_segment_line(meta[span["id"]]) for span in group if span["id"] in meta)
    lines.append("EARLIER SEGMENTS")
    lines.extend(_segment_line(meta[sid]) for sid in earlier_ids if sid in meta)
    return "\n".join(lines)


def link_assertions(
    result: LinkResult,
    presented: list[tuple[str, str]],
    by: AgentRef,
    vocab_version: str,
    errors: list[str],
) -> list[Assertion]:
    allowed = set(presented)
    assertions: list[Assertion] = []
    for relation in result.relations:
        pair = (relation.new_span_id, relation.earlier_span_id)
        if pair not in allowed:
            errors.append(
                f"dropped relation for unjudged pair {relation.new_span_id}/{relation.earlier_span_id}"
            )
            continue
        assertions.append(
            Assertion(
                id=ids.new_id("as_"),
                ts=ids.utc_now(),
                by=by,
                level="record",
                type="relation",
                predicate=relation.relation,
                subtype=relation.subtype,
                subject=[relation.new_span_id],
                object=[relation.earlier_span_id],
                grade=relation.grade if relation.grade in ("explicit", "inferred") else "inferred",
                evidence=[
                    Evidence(span=relation.new_span_id, quote=relation.quote_new),
                    Evidence(span=relation.earlier_span_id, quote=relation.quote_earlier),
                ],
                gloss=relation.gloss,
                confidence=relation.confidence,
                vocab_version=vocab_version,
            )
        )
    return assertions
