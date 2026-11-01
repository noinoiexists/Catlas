"""Extract agent: annotate a trace's canonical self spans (PLAN §13.1)."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict

from .. import config as config_mod
from .. import embed, ids
from ..models import AgentRef, Assertion, Evidence
from . import handle_rows


class _DTO(BaseModel):
    model_config = ConfigDict(extra="ignore")


class HandleProposal(_DTO):
    handle_id: str | None = None
    new_label: str | None = None
    new_kind: str | None = None
    quote: str = ""
    confidence: float | None = None


class SpanAnnotation(_DTO):
    span_id: str
    unit_types: list[str] = []
    unmapped_label: str | None = None
    external_text: bool = False
    external_quote: str | None = None
    handles: list[HandleProposal] = []


class Uptake(_DTO):
    span_id: str
    ai_span_id: str
    relation: str = ""
    quote: str = ""
    ai_quote: str = ""
    confidence: float | None = None


class ExtractResult(_DTO):
    spans: list[SpanAnnotation] = []
    uptake: list[Uptake] = []


def select_handles(home: Path, span_ids: list[str], limit: int = 25) -> list[dict]:
    handles = handle_rows(home)
    if len(handles) <= limit:
        return handles
    model = config_mod.load().embed_model
    vectors = embed.load_vectors(home, model or "")
    span_vectors = [vectors[sid] for sid in span_ids if sid in vectors]
    if not span_vectors:
        return handles[:limit]
    trace_vector = np.mean(np.vstack(span_vectors), axis=0)
    norm = float(np.linalg.norm(trace_vector))
    if norm:
        trace_vector = trace_vector / norm

    scored, unscored = [], []
    for handle in handles:
        vector = vectors.get(f"hd:{handle['handle']}")
        if vector is None:
            unscored.append(handle)
        else:
            scored.append((float(np.dot(trace_vector, vector)), handle))
    scored.sort(key=lambda item: (-item[0], item[1]["handle"]))
    ordered = [handle for _, handle in scored] + unscored
    return ordered[:limit]


def build_user_message(trace, spans: list[dict], preceding: str | None, handles: list[dict]) -> str:
    date = trace.expressed_at or "undated"
    lines = [f"DOCUMENT: {trace.document_title or ''} | {date} | {trace.channel}"]
    if preceding is not None:
        lines.append("PRECEDING AI MESSAGE:")
        lines.append(preceding)
    lines.append("SELF SPANS TO ANNOTATE:")
    lines.extend(f"[{span['id']}] {span['text']}" for span in spans)
    lines.append("EXISTING HANDLES:")
    lines.extend(f"[{h['handle']}] ({h['kind']}) {h['label']}" for h in handles)
    return "\n".join(lines)


def _assertion(by, version, type_, predicate, subject, object_=(), evidence=(), **kwargs):
    return Assertion(
        id=ids.new_id("as_"),
        ts=ids.utc_now(),
        by=by,
        level="record",
        type=type_,
        predicate=predicate,
        subject=list(subject),
        object=list(object_),
        evidence=list(evidence),
        vocab_version=version,
        **kwargs,
    )


def extract_assertions(
    result: ExtractResult,
    span_map: dict[str, str],
    ai_span_ids: set[str],
    by: AgentRef,
    vocab_version: str,
    errors: list[str],
) -> list[Assertion]:
    assertions: list[Assertion] = []
    minted: dict[str, str] = {}

    for annotation in result.spans:
        if annotation.span_id not in span_map:
            errors.append(f"dropped span id {annotation.span_id}")
            continue
        text = span_map[annotation.span_id]
        quote = text[:120]

        for unit_type in annotation.unit_types:
            assertions.append(
                _assertion(
                    by, vocab_version, "unit", unit_type, [annotation.span_id],
                    evidence=[Evidence(span=annotation.span_id, quote=quote)],
                )
            )
        if annotation.unmapped_label:
            assertions.append(
                _assertion(
                    by, vocab_version, "unit", f"unmapped:{annotation.unmapped_label}",
                    [annotation.span_id],
                    evidence=[Evidence(span=annotation.span_id, quote=quote)],
                )
            )
        if annotation.external_text:
            assertions.append(
                _assertion(
                    by, vocab_version, "authorship", "likely_external_text",
                    [annotation.span_id],
                    evidence=[
                        Evidence(
                            span=annotation.span_id,
                            quote=annotation.external_quote or quote,
                        )
                    ],
                )
            )
        for handle in annotation.handles:
            evidence = [Evidence(span=annotation.span_id, quote=handle.quote or quote)]
            if handle.handle_id:
                assertions.append(
                    _assertion(
                        by, vocab_version, "handle_member", "member_of",
                        [annotation.span_id], object_=[handle.handle_id], evidence=evidence,
                    )
                )
            elif handle.new_label:
                key = ids.normalize(handle.new_label)
                handle_id = minted.get(key)
                if handle_id is None:
                    handle_id = ids.new_id("hd_")
                    minted[key] = handle_id
                    assertions.append(
                        _assertion(
                            by, vocab_version, "handle_label", handle.new_kind or "unknown",
                            [handle_id], evidence=evidence,
                            label=handle.new_label,
                        )
                    )
                assertions.append(
                    _assertion(
                        by, vocab_version, "handle_member", "member_of",
                        [annotation.span_id], object_=[handle_id], evidence=evidence,
                    )
                )

    for uptake in result.uptake:
        if uptake.span_id not in span_map:
            errors.append(f"dropped span id {uptake.span_id}")
            continue
        if uptake.ai_span_id not in ai_span_ids:
            errors.append(f"dropped AI span id {uptake.ai_span_id}")
            continue
        assertions.append(
            _assertion(
                by, vocab_version, "relation", uptake.relation,
                [uptake.span_id], object_=[uptake.ai_span_id],
                evidence=[
                    Evidence(span=uptake.span_id, quote=uptake.quote),
                    Evidence(span=uptake.ai_span_id, quote=uptake.ai_quote),
                ],
            )
        )

    return assertions
