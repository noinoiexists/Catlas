"""Hybrid search over canonical spans (PLAN §10.2)."""

from __future__ import annotations

import math
import random
import re
import sqlite3
from collections import Counter
from pathlib import Path

import numpy as np

from . import config as config_mod
from . import embed
from . import projection
from .llm import get_llm

STOPWORDS = {
    "the", "and", "for", "are", "but", "not", "you", "all", "any", "can", "had", "her",
    "was", "one", "our", "out", "has", "have", "his", "how", "its", "may", "new", "now",
    "old", "see", "two", "way", "who", "boy", "did", "she", "use", "that", "with", "this",
    "from", "they", "will", "would", "there", "their", "what", "about", "which", "when",
    "were", "been", "than", "then", "them", "these", "those", "into", "over", "also",
}

_TOKEN = re.compile(r"[a-z0-9]+")
_TIEBREAK = "s.id ASC"
_RRF_K = 60

_SELECT = (
    "SELECT s.id AS span_id, s.text, s.author, s.channel, s.kind, s.document,"
    " s.trace AS trace_id, t.document_title, s.first_seen_at, t.precision"
    " FROM spans s JOIN traces t ON t.id = s.trace"
)

_VECTOR_CACHE: dict = {"stamp": None, "model": None, "vectors": {}}


def _tokens(query: str) -> list[str]:
    seen: list[str] = []
    for token in _TOKEN.findall(query.lower()):
        if len(token) < 3 or token in STOPWORDS or token in seen:
            continue
        seen.append(token)
        if len(seen) == 16:
            break
    return seen


def _filters(
    author, kinds, channels, time_from, time_to, handle_id,
    include_noncurrent, include_side_branches, before, exclude_documents,
    at_or_before, exclude_spans,
) -> tuple[list[str], list]:
    clauses = ["s.is_canonical = 1"]
    params: list = []
    if not include_noncurrent:
        clauses.append("s.in_current = 1")
    if not include_side_branches:
        clauses.append("s.on_main_path = 1")
    if author != "any":
        clauses.append("s.author = ?")
        params.append(author)
    if kinds:
        clauses.append(f"s.kind IN ({','.join('?' for _ in kinds)})")
        params.extend(kinds)
    if channels:
        clauses.append(f"s.channel IN ({','.join('?' for _ in channels)})")
        params.extend(channels)
    if time_from:
        clauses.append("s.first_seen_at >= ?")
        params.append(time_from)
    if time_to:
        clauses.append("s.first_seen_at <= ?")
        params.append(time_to)
    if before:
        clauses.append("s.first_seen_at < ?")
        params.append(before)
    if at_or_before:
        clauses.append("s.first_seen_at <= ?")
        params.append(at_or_before)
    if exclude_documents:
        clauses.append(f"s.document NOT IN ({','.join('?' for _ in exclude_documents)})")
        params.extend(exclude_documents)
    if exclude_spans:
        clauses.append(f"s.id NOT IN ({','.join('?' for _ in exclude_spans)})")
        params.extend(exclude_spans)
    if handle_id:
        clauses.append(
            "EXISTS (SELECT 1 FROM assertion_refs rs JOIN assertions a ON a.id = rs.assertion"
            " JOIN assertion_refs ro ON ro.assertion = a.id AND ro.role = 'object'"
            " JOIN assertion_status st ON st.id = a.id"
            " WHERE rs.role = 'subject' AND rs.ref = s.id AND a.type = 'handle_member'"
            f" AND ro.ref = ? AND {projection.active_sql('st')})"
        )
        params.append(handle_id)
        # A7 + A16: a handle with label assertions but no active label is excluded.
        clauses.append(
            "NOT (EXISTS (SELECT 1 FROM assertion_refs rl JOIN assertions al ON al.id = rl.assertion"
            " WHERE al.type = 'handle_label' AND rl.role = 'subject' AND rl.ref = ?)"
            " AND NOT EXISTS (SELECT 1 FROM assertion_refs rl JOIN assertions al ON al.id = rl.assertion"
            " JOIN assertion_status sl ON sl.id = al.id WHERE al.type = 'handle_label'"
            " AND rl.role = 'subject' AND rl.ref = ?"
            f" AND {projection.active_sql('sl')}))"
        )
        params.extend([handle_id, handle_id])
    return clauses, params


def _vectors(home: Path, model: str) -> dict[str, np.ndarray]:
    path = embed.db_path(home)
    if not path.exists():
        return {}
    stamp = path.stat().st_mtime_ns
    if _VECTOR_CACHE["stamp"] == stamp and _VECTOR_CACHE["model"] == model:
        return _VECTOR_CACHE["vectors"]
    vectors = embed.load_vectors(home, model)
    _VECTOR_CACHE.update(stamp=stamp, model=model, vectors=vectors)
    return vectors


def _quarter(value: str | None) -> str:
    if not value or len(value) < 7 or not value[5:7].isdigit():
        return "undated"
    return f"{value[:4]}Q{(int(value[5:7]) - 1) // 3 + 1}"


def _diversify(ranked: list[tuple[str, float]], rows: dict, limit: int) -> list[tuple[str, float]]:
    quarter_cap = math.ceil(limit / 3)
    docs: Counter = Counter()
    quarters: Counter = Counter()
    out: list[tuple[str, float]] = []
    for span_id, score in ranked:
        row = rows.get(span_id)
        if row is None:
            continue
        document = row["document"]
        quarter = _quarter(row["first_seen_at"])
        if docs[document] >= 3 or quarters[quarter] >= quarter_cap:
            continue
        docs[document] += 1
        quarters[quarter] += 1
        out.append((span_id, score))
        if len(out) == limit:
            break
    return out


def search(
    query=None,
    mode="hybrid",
    author="self",
    kinds=None,
    channels=None,
    time_from=None,
    time_to=None,
    handle_id=None,
    include_noncurrent=False,
    include_side_branches=False,
    before=None,
    exclude_documents=(),
    limit=20,
    diversify=True,
    seed=0,
    at_or_before=None,
    exclude_spans=None,
) -> dict:
    home = config_mod.load().home
    conn = projection.connect(home)
    conn.row_factory = sqlite3.Row
    try:
        clauses, params = _filters(
            author, kinds, channels, time_from, time_to, handle_id,
            include_noncurrent, include_side_branches, before, list(exclude_documents),
            at_or_before, list(exclude_spans or []),
        )
        where = " WHERE " + " AND ".join(clauses)
        all_rows = conn.execute(
            f"{_SELECT}{where} ORDER BY {_TIEBREAK}", params
        ).fetchall()
        rows = {r["span_id"]: r for r in all_rows}
        base_ids = [r["span_id"] for r in all_rows]

        ranked: list[tuple[str, float]] = []
        mode_used = mode
        embeddings_used = False
        tokens = _tokens(query) if query else []

        def fts_ranking() -> list[str]:
            if not tokens:
                return []
            expression = " OR ".join(f'"{t}"' for t in tokens)
            found = conn.execute(
                "SELECT s.id FROM spans_fts JOIN spans s ON s.id = spans_fts.span_id"
                f"{where} AND spans_fts MATCH ?"
                " ORDER BY bm25(spans_fts) ASC, s.id ASC LIMIT 100",
                params + [expression],
            ).fetchall()
            return [r[0] for r in found]

        def semantic_ranking() -> list[tuple[str, float]] | None:
            model = config_mod.load().embed_model
            if not model or not query:
                return None
            vectors = _vectors(home, model)
            if not vectors:
                return None
            available = [sid for sid in base_ids if sid in vectors]
            if not available:
                return None
            try:
                qvec = np.asarray(get_llm().embed([query])[0], dtype=np.float32)
            except Exception:  # endpoint unavailable: fall back to FTS
                return None
            norm = float(np.linalg.norm(qvec))
            if norm:
                qvec = qvec / norm
            matrix = np.vstack([vectors[sid] for sid in available])
            scores = matrix @ qvec
            order = sorted(zip(available, scores.tolist()), key=lambda x: (-x[1], x[0]))
            return order[:100]

        if mode == "random":
            rng = random.Random(seed)
            picked = rng.sample(base_ids, min(limit, len(base_ids))) if base_ids else []
            ranked = [(sid, 0.0) for sid in picked]
        elif mode == "fts":
            ranked = [
                (sid, 1.0 / (_RRF_K + rank))
                for rank, sid in enumerate(fts_ranking(), start=1)
            ]
        elif mode == "semantic":
            semantic = semantic_ranking()
            if semantic is None:
                mode_used = "fts"
                ranked = [
                    (sid, 1.0 / (_RRF_K + rank))
                    for rank, sid in enumerate(fts_ranking(), start=1)
                ]
            else:
                embeddings_used = True
                ranked = semantic
        else:  # hybrid
            semantic = semantic_ranking()
            if semantic is None:
                mode_used = "fts"
                ranked = [
                    (sid, 1.0 / (_RRF_K + rank))
                    for rank, sid in enumerate(fts_ranking(), start=1)
                ]
            else:
                embeddings_used = True
                scores: dict[str, float] = {}
                for rank, sid in enumerate(fts_ranking(), start=1):
                    scores[sid] = scores.get(sid, 0.0) + 1.0 / (_RRF_K + rank)
                for rank, (sid, _cos) in enumerate(semantic, start=1):
                    scores[sid] = scores.get(sid, 0.0) + 1.0 / (_RRF_K + rank)
                ranked = sorted(scores.items(), key=lambda x: (-x[1], x[0]))

        selected = _diversify(ranked, rows, limit) if diversify else ranked[:limit]
        results = []
        for span_id, score in selected:
            row = rows[span_id]
            text = row["text"]
            truncated = len(text) > 700
            results.append(
                {
                    "span_id": span_id,
                    "text": text[:700],
                    "truncated": truncated,
                    "author": row["author"],
                    "channel": row["channel"],
                    "kind": row["kind"],
                    "document": row["document"],
                    "document_title": row["document_title"],
                    "first_seen_at": row["first_seen_at"],
                    "precision": row["precision"],
                    "trace_id": row["trace_id"],
                    "handles": _handles_for(conn, span_id),
                    "n_assertions": _n_assertions(conn, span_id),
                    "score": score,
                }
            )

        return {
            "results": results,
            "scope": {
                "filters": {
                    "query": query,
                    "mode": mode,
                    "author": author,
                    "kinds": list(kinds) if kinds else None,
                    "channels": list(channels) if channels else None,
                    "time_from": time_from,
                    "time_to": time_to,
                    "handle_id": handle_id,
                    "include_noncurrent": include_noncurrent,
                    "include_side_branches": include_side_branches,
                    "before": before,
                    "at_or_before": at_or_before,
                    "exclude_documents": list(exclude_documents),
                    "exclude_spans": list(exclude_spans or []),
                    "limit": limit,
                    "diversify": diversify,
                    "seed": seed,
                },
                "mode_used": mode_used,
                "embeddings_used": embeddings_used,
                "channels_in_range": _channel_range(all_rows),
                "note": "Results cover only captured traces. Absence here is not absence "
                "in the person's thinking.",
            },
        }
    finally:
        conn.close()


def _handles_for(conn: sqlite3.Connection, span_id: str) -> list[str]:
    rows = conn.execute(
        "SELECT DISTINCT hl.label FROM handle_labels hl"
        " JOIN assertions a ON a.type = 'handle_member'"
        " JOIN assertion_refs ro ON ro.assertion = a.id AND ro.role = 'object' AND ro.ref = hl.handle"
        " JOIN assertion_refs rs ON rs.assertion = a.id AND rs.role = 'subject' AND rs.ref = ?"
        " JOIN assertion_status st ON st.id = a.id"
        f" WHERE {projection.active_sql('st')} AND hl.label IS NOT NULL"
        " ORDER BY hl.label",
        (span_id,),
    ).fetchall()
    return [r[0] for r in rows]


def _n_assertions(conn: sqlite3.Connection, span_id: str) -> int:
    return conn.execute(
        "SELECT COUNT(DISTINCT assertion) FROM assertion_refs WHERE ref = ?", (span_id,)
    ).fetchone()[0]


def _channel_range(rows) -> dict:
    out: dict[str, dict] = {}
    for row in rows:
        channel = row["channel"]
        seen = row["first_seen_at"]
        if channel not in out:
            out[channel] = {"first": seen, "last": seen}
        else:
            if seen is not None and (out[channel]["first"] is None or seen < out[channel]["first"]):
                out[channel]["first"] = seen
            if seen is not None and (out[channel]["last"] is None or seen > out[channel]["last"]):
                out[channel]["last"] = seen
    return out
