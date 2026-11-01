"""Consolidate agent: propose handle identities (PLAN §13.3). Never merges."""

from __future__ import annotations

from pathlib import Path

import numpy as np
from pydantic import BaseModel, ConfigDict

from .. import config as config_mod
from .. import embed, ids
from ..models import AgentRef, Assertion, Evidence
from . import identity_linked, member_spans

MIN_SIMILARITY = 0.75
MAX_CANDIDATES = 5


class _DTO(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Judgment(_DTO):
    candidate_handle_id: str
    relation: str = "none"
    direction: str | None = None
    span_a: str | None = None
    quote_a: str | None = None
    span_b: str | None = None
    quote_b: str | None = None
    gloss: str | None = None
    confidence: float | None = None


class ConsolidateResult(_DTO):
    judgments: list[Judgment] = []


def find_candidates(home: Path, handle_id: str, existing: list[dict], limit: int = MAX_CANDIDATES) -> list[dict]:
    model = config_mod.load().embed_model
    vectors = embed.load_vectors(home, model or "")
    own = vectors.get(f"hd:{handle_id}")
    if own is None:
        return []
    scored = []
    for handle in existing:
        other = handle["handle"]
        if other == handle_id:
            continue
        vector = vectors.get(f"hd:{other}")
        if vector is None:
            continue
        similarity = float(np.dot(own, vector))
        if similarity >= MIN_SIMILARITY and not identity_linked(home, handle_id, other):
            scored.append((similarity, handle))
    scored.sort(key=lambda item: (-item[0], item[1]["handle"]))
    return [handle for _, handle in scored[:limit]]


def build_user_message(handle: dict, handle_members: list[dict], candidates: list[dict], candidate_members: dict) -> str:
    lines = [
        f"HANDLE A: [{handle['id']}] ({handle['kind']}) {handle['label']}",
        "A MEMBER SPANS:",
    ]
    lines.extend(f"[{m['id']}] {m['text'][:300]}" for m in handle_members)
    lines.append("CANDIDATES:")
    for candidate in candidates:
        lines.append(f"HANDLE B: [{candidate['handle']}] ({candidate['kind']}) {candidate['label']}")
        lines.extend(
            f"[{m['id']}] {m['text'][:300]}" for m in candidate_members[candidate["handle"]]
        )
    return "\n".join(lines)


def consolidate_assertions(
    result: ConsolidateResult,
    handle: dict,
    candidates: list[dict],
    by: AgentRef,
    vocab_version: str,
    errors: list[str],
) -> list[Assertion]:
    by_id = {candidate["handle"]: candidate for candidate in candidates}
    assertions: list[Assertion] = []
    for judgment in result.judgments:
        if judgment.candidate_handle_id not in by_id:
            errors.append(f"dropped unknown candidate {judgment.candidate_handle_id}")
            continue
        if judgment.relation == "none":
            continue
        if judgment.relation == "same_as":
            subject, object_ = [handle["id"]], [judgment.candidate_handle_id]
        elif judgment.relation == "narrower_than":
            if judgment.direction == "a_narrower":
                subject, object_ = [handle["id"]], [judgment.candidate_handle_id]
            elif judgment.direction == "b_narrower":
                subject, object_ = [judgment.candidate_handle_id], [handle["id"]]
            else:
                errors.append(
                    f"dropped narrower_than without direction for {judgment.candidate_handle_id}"
                )
                continue
        else:
            errors.append(f"dropped unknown identity relation {judgment.relation}")
            continue

        evidence = []
        if judgment.span_a and judgment.quote_a:
            evidence.append(Evidence(span=judgment.span_a, quote=judgment.quote_a))
        if judgment.span_b and judgment.quote_b:
            evidence.append(Evidence(span=judgment.span_b, quote=judgment.quote_b))
        assertions.append(
            Assertion(
                id=ids.new_id("as_"),
                ts=ids.utc_now(),
                by=by,
                level="record",
                type="handle_identity",
                predicate=judgment.relation,
                subject=subject,
                object=object_,
                evidence=evidence,
                gloss=judgment.gloss,
                confidence=judgment.confidence,
                vocab_version=vocab_version,
            )
        )
    return assertions
