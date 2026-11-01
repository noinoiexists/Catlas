"""MCP server (PLAN §15).

Every tool is a plain Python function that tests call directly; thin MCPServer
wrappers register them. No tool writes traces, self-reports or adjudications.
"""

from __future__ import annotations

import difflib
import re
import sqlite3
from pathlib import Path

from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError

from . import config as config_mod
from . import embed, ids, projection, validator
from .models import Assertion
from .search import _tokens, search as _search
from .store import Store

SCOPE_NOTE = (
    "Results cover only captured traces. Absence here is not absence in the person's thinking."
)

INSTRUCTIONS = """You are querying COG: a repository of selected traces of one person's intellectual activity (their notes,
messages, fragments, and dated self-reports). It is a partial, indirect record. It is not the person's mind.

1. Ground every claim about the person's thinking in cited spans as [sp_...]; quote exact text when wording matters.
2. Say what traces express and when ("a note first seen 2024-03 argues..."), never what the person believes,
   intends, feels, or is. Their self-understanding is authoritative; it appears here only as dated self_report
   traces (search kinds=["self_report"]), which never erase earlier traces.
3. Absence of evidence is not evidence of absence. Before any negative or temporal claim, call coverage and
   state the scope. Changes in volume over time may reflect capture habits, not interest.
4. Structure answers as: SCOPE / IN THE RECORD / INTERPRETATION (machine; give confidence and the status of any
   stored assertions used) / NOT DETERMINABLE FROM THE RECORD.
5. Searches default to text the person wrote. AI-assistant text is context, never the person's idea; if an idea
   first appears in an AI turn, say so.
6. 'proposed' assertions are unreviewed machine interpretations. 'rejected' ones show where the machine misread.
   Handles are provisional groupings, not established ideas; possible merges are unconfirmed.
7. You may challenge factual claims and point out inconsistencies between traces. You may not decide what the
   person "really" thinks, and you must not offer conclusions about personality or identity.
8. Write only via propose, only when the user asks or approves, always with verbatim quotes.
"""

INVESTIGATE_PROMPT = """Investigate in COG: {question}
Protocol:
1. Restate the question as a question about the record. Call coverage for the relevant period.
2. Gather evidence with at least three differently worded searches; use handles, assertions, timeline and
   context as relevant. Read context around key spans before interpreting them.
3. Formulate 2-3 competing readings of the evidence.
4. For each reading, search specifically for counter-evidence; note the queries used.
5. Base-rate check for any claimed recurring pattern: search mode="random", limit=30, seed=1, and estimate how
   often the pattern appears in arbitrary spans.
6. Answer in the four-section structure; rate each reading weak/moderate/strong *within the record*.
7. Offer (do not perform) to save a reading via propose(type="hypothesis", predicate="pattern") with scope,
   evidence (>=3 spans) and counter_evidence.
"""


def _home() -> Path:
    return config_mod.load().home


def _open() -> sqlite3.Connection:
    conn = projection.connect(_home())
    conn.row_factory = sqlite3.Row
    return conn


def _scope(filters: dict) -> dict:
    return {"filters": filters, "note": SCOPE_NOTE}


def _span_list(conn: sqlite3.Connection, trace_id: str) -> list[dict]:
    return [
        {"id": row["id"], "seq": row["seq"], "author": row["author"], "text": row["text"]}
        for row in conn.execute(
            "SELECT id, seq, author, text FROM spans WHERE trace = ? ORDER BY seq", (trace_id,)
        )
    ]


# ---------------------------------------------------------------- search

def search(
    query=None, mode="hybrid", author="self", kinds=None, channels=None, time_from=None,
    time_to=None, handle_id=None, include_noncurrent=False, include_side_branches=False,
    limit=20, seed=0, at_or_before=None, exclude_spans=None,
) -> dict:
    return _search(
        query=query, mode=mode, author=author, kinds=kinds, channels=channels,
        time_from=time_from, time_to=time_to, handle_id=handle_id,
        include_noncurrent=include_noncurrent, include_side_branches=include_side_branches,
        limit=limit, seed=seed, at_or_before=at_or_before, exclude_spans=exclude_spans,
    )


# ---------------------------------------------------------------- context

def context(id: str, window: int = 2) -> dict:
    conn = _open()
    try:
        span = conn.execute("SELECT * FROM spans WHERE id = ?", (id,)).fetchone()
        trace_id = span["trace"] if span else id
        trace = conn.execute("SELECT * FROM traces WHERE id = ?", (trace_id,)).fetchone()
        if trace is None:
            return {"error": f"unknown id {id}", "id": id, "scope": _scope({"id": id, "window": window})}
        spans = [
            dict(row)
            for row in conn.execute(
                'SELECT id, seq, start, "end", text, author, first_seen_at FROM spans'
                " WHERE trace = ? ORDER BY seq",
                (trace_id,),
            )
        ]
        span_ids = [row["id"] for row in spans]
        if span:
            index = span_ids.index(span["id"])
            shown = spans[max(0, index - window) : index + window + 1]
        else:
            shown = spans

        parent_traces = (
            [{"trace": trace["parent"], "spans": _span_list(conn, trace["parent"])}]
            if trace["parent"]
            else []
        )
        child_traces = [
            {"trace": row[0], "spans": _span_list(conn, row[0])}
            for row in conn.execute(
                f"SELECT id FROM traces tr WHERE parent = ? ORDER BY {projection.trace_order('tr')}",
                (trace_id,),
            )
        ]
        revisions = {"previous": None, "next": None}
        if trace["kind"] in ("note_revision", "self_report", "document"):
            revisions["previous"] = trace["parent"]
            following = conn.execute(
                "SELECT id FROM traces WHERE parent = ? ORDER BY rowid LIMIT 1", (trace_id,)
            ).fetchone()
            revisions["next"] = following[0] if following else None

        refs = span_ids + [trace_id]
        marks = ",".join("?" for _ in refs)
        edges = [
            dict(row)
            for row in conn.execute(
                f"SELECT src, dst, kind FROM edges WHERE src IN ({marks}) OR dst IN ({marks})"
                " ORDER BY kind, src, dst",
                refs + refs,
            )
        ]
        active = [
            {"id": row["id"], "type": row["type"], "predicate": row["predicate"],
             "status": row["status"], "gloss": row["gloss"]}
            for row in conn.execute(
                "SELECT DISTINCT a.id, a.type, a.predicate, s.status, a.gloss, a.ts"
                " FROM assertions a JOIN assertion_refs r ON r.assertion = a.id"
                " JOIN assertion_status s ON s.id = a.id"
                f" WHERE r.ref IN ({marks}) AND s.status NOT IN ('rejected','superseded')"
                " ORDER BY a.ts DESC, a.id ASC",
                refs,
            )
        ]
        return {
            "id": id,
            "span": dict(span) if span else None,
            "trace": {k: trace[k] for k in ("id", "kind", "channel", "document", "document_title",
                                            "expressed_at", "precision", "role")},
            "spans": shown,
            "parent_traces": parent_traces,
            "child_traces": child_traces,
            "revisions": revisions,
            "edges": edges,
            "assertions": active,
            "scope": _scope({"id": id, "window": window}),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------- document

def _revision_chain(rows: list[dict]) -> list[dict]:
    by_id = {row["id"]: row for row in rows}
    parents = {row["parent"] for row in rows if row["parent"]}
    heads = [row for row in rows if row["id"] not in parents] or rows
    ordered: list[dict] = []
    seen: set[str] = set()
    for head in sorted(
        heads,
        key=lambda r: (
            r["expressed_at"] or "",
            projection.PRECISION_RANK.get(r["precision"], 4),
            r["id"],
        ),
    ):
        chain = []
        current = head
        while current is not None and current["id"] not in seen:
            chain.append(current)
            seen.add(current["id"])
            current = by_id.get(current["parent"]) if current["parent"] else None
        ordered.extend(reversed(chain))
    return ordered


def document(document_id: str, diff: bool = False, max_chars: int = 20000) -> dict:
    conn = _open()
    try:
        rows = [
            dict(row)
            for row in conn.execute(
                f"SELECT * FROM traces tr WHERE document = ? ORDER BY {projection.trace_order('tr')}",
                (document_id,),
            )
        ]
        if not rows:
            return {"error": f"unknown document {document_id}", "scope": _scope({"document_id": document_id})}
        filters = {"document_id": document_id, "diff": diff, "max_chars": max_chars}
        if any(row["kind"] == "chat_message" for row in rows):
            messages, used, truncated = [], 0, False
            for trace in rows:
                remaining = max_chars - used
                if remaining <= 0:
                    truncated = True
                    break
                text = trace["text"]
                if len(text) > remaining:
                    text = text[:remaining]
                    truncated = True
                used += len(text)
                messages.append(
                    {
                        "trace": trace["id"],
                        "role": trace["role"],
                        "date": trace["expressed_at"],
                        "precision": trace["precision"],
                        "span_ids": [row["id"] for row in conn.execute(
                            "SELECT id FROM spans WHERE trace = ? ORDER BY seq", (trace["id"],)
                        )],
                        "text": text,
                        "on_main_path": bool(trace["on_main_path"]),
                    }
                )
            return {"document": document_id, "kind": "chat", "messages": messages,
                    "truncated": truncated, "scope": _scope(filters)}

        ordered = _revision_chain(rows)
        diffs = []
        if diff:
            for previous, current in zip(ordered, ordered[1:]):
                diffs.append(
                    "\n".join(
                        difflib.unified_diff(
                            previous["text"].splitlines(), current["text"].splitlines(),
                            fromfile=previous["id"], tofile=current["id"], lineterm="",
                        )
                    )
                )
        latest = ordered[-1]
        return {
            "document": document_id,
            "kind": "notes",
            "revisions": [
                {"trace": row["id"], "date": row["expressed_at"], "precision": row["precision"]}
                for row in ordered
            ],
            "latest_text": latest["text"][:max_chars],
            "truncated": len(latest["text"]) > max_chars,
            "diffs": diffs,
            "scope": _scope(filters),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------- handles

def _handle_labels(conn, handle: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT a.id, a.label, a.predicate AS kind, a.ts, s.status"
            " FROM assertions a JOIN assertion_refs r ON r.assertion = a.id AND r.role = 'subject'"
            " JOIN assertion_status s ON s.id = a.id"
            " WHERE a.type = 'handle_label' AND r.ref = ? ORDER BY a.ts, a.id",
            (handle,),
        )
    ]


def _handle_members(conn, handle: str) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            "SELECT s.id AS span, re.quote AS quote, s.first_seen_at AS date, st.status,"
            " a.confidence"
            " FROM assertions a"
            " JOIN assertion_refs rsub ON rsub.assertion = a.id AND rsub.role = 'subject'"
            " JOIN assertion_refs ro ON ro.assertion = a.id AND ro.role = 'object'"
            " JOIN assertion_status st ON st.id = a.id"
            " LEFT JOIN assertion_refs re ON re.assertion = a.id AND re.role = 'evidence'"
            "      AND re.ref = rsub.ref"
            " JOIN spans s ON s.id = rsub.ref"
            " JOIN traces t ON t.id = s.trace"
            " WHERE a.type = 'handle_member' AND ro.ref = ?"
            f" AND {projection.active_sql('st')}"
            f" ORDER BY COALESCE(s.first_seen_at, ''), {projection.precision_case('t')},"
            " t.id, s.seq, s.id",
            (handle,),
        )
    ]


def _handle_status(conn, handle: str) -> str:
    labels = _handle_labels(conn, handle)
    active = [label for label in labels if label["status"] in projection.ACTIVE_STATUSES]
    if active:
        return active[-1]["status"]
    return "rejected" if labels else "unlabeled"


def handles(query=None, handle_id=None, limit=50) -> dict:
    conn = _open()
    try:
        if handle_id:
            labels = _handle_labels(conn, handle_id)
            identities = [
                dict(row)
                for row in conn.execute(
                    "SELECT a.id, a.predicate, a.ts, s.status, a.gloss FROM assertions a"
                    " JOIN assertion_refs r ON r.assertion = a.id"
                    " JOIN assertion_status s ON s.id = a.id"
                    " WHERE a.type = 'handle_identity' AND r.ref = ?"
                    " ORDER BY a.ts, a.id",
                    (handle_id,),
                )
            ]
            group = _endorsed_group(conn, handle_id)
            return {
                "handle": handle_id,
                "status": _handle_status(conn, handle_id),
                "label_history": labels,
                "members": _handle_members(conn, handle_id),
                "identity_edges": identities,
                "endorsed_group": group,
                "scope": _scope({"query": query, "handle_id": handle_id, "limit": limit}),
            }

        rows = []
        candidates = _all_handles(conn)
        for handle in sorted(candidates):
            labels = _handle_labels(conn, handle)
            if query and not any(query.lower() in (label["label"] or "").lower() for label in labels):
                continue
            members = _handle_members(conn, handle)
            active_label = next(
                (label for label in reversed(labels)
                 if label["status"] in projection.ACTIVE_STATUSES),
                None,
            )
            merges = conn.execute(
                "SELECT COUNT(*) FROM assertions a JOIN assertion_refs r ON r.assertion = a.id"
                " JOIN assertion_status s ON s.id = a.id"
                " WHERE a.type = 'handle_identity' AND s.status = 'proposed' AND r.ref = ?",
                (handle,),
            ).fetchone()[0]
            rows.append(
                {
                    "handle": handle,
                    "label": active_label["label"] if active_label else (labels[-1]["label"] if labels else None),
                    "kind": active_label["kind"] if active_label else (labels[-1]["kind"] if labels else None),
                    "status": _handle_status(conn, handle),
                    "member_count": len({member["span"] for member in members}),
                    "first_seen_at": members[0]["date"] if members else None,
                    "last_seen_at": members[-1]["date"] if members else None,
                    "possible_merges": merges,
                }
            )
        rows.sort(key=lambda row: (-row["member_count"], row["handle"]))
        return {
            "handles": rows[:limit],
            "scope": _scope({"query": query, "handle_id": None, "limit": limit}),
        }
    finally:
        conn.close()


def _all_handles(conn) -> set[str]:
    found = set()
    for row in conn.execute(
        "SELECT DISTINCT r.ref FROM assertion_refs r JOIN assertions a ON a.id = r.assertion"
        " WHERE a.type = 'handle_label' AND r.role = 'subject'"
    ):
        found.add(row[0])
    for row in conn.execute(
        "SELECT DISTINCT r.ref FROM assertion_refs r JOIN assertions a ON a.id = r.assertion"
        " WHERE a.type = 'handle_member' AND r.role = 'object'"
    ):
        found.add(row[0])
    return found


def _endorsed_group(conn, handle: str) -> list[str]:
    adjacency: dict[str, set[str]] = {}
    for row in conn.execute(
        "SELECT a.id FROM assertions a JOIN assertion_status s ON s.id = a.id"
        " WHERE a.type = 'handle_identity' AND a.predicate = 'same_as' AND s.status = 'endorsed'"
    ):
        refs = [
            r[0]
            for r in conn.execute(
                "SELECT ref FROM assertion_refs WHERE assertion = ? AND role IN ('subject','object')",
                (row[0],),
            )
        ]
        if len(refs) == 2:
            adjacency.setdefault(refs[0], set()).add(refs[1])
            adjacency.setdefault(refs[1], set()).add(refs[0])
    group, stack = set(), [handle]
    while stack:
        current = stack.pop()
        if current in group:
            continue
        group.add(current)
        stack.extend(adjacency.get(current, ()))
    return sorted(group)


# ---------------------------------------------------------------- assertions

def assertions(about=None, type=None, predicate=None, status=None, include_rejected=False, limit=50) -> dict:
    conn = _open()
    try:
        clauses = ["1=1"]
        params: list = []
        if about:
            clauses.append(
                "EXISTS (SELECT 1 FROM assertion_refs r WHERE r.assertion = a.id AND r.ref = ?)"
            )
            params.append(about)
        if type:
            clauses.append("a.type = ?")
            params.append(type)
        if predicate:
            clauses.append("a.predicate = ?")
            params.append(predicate)
        if status:
            clauses.append("s.status = ?")
            params.append(status)
        if not include_rejected:
            clauses.append("s.status != 'rejected'")
        rows = conn.execute(
            "SELECT a.id FROM assertions a JOIN assertion_status s ON s.id = a.id"
            f" WHERE {' AND '.join(clauses)} ORDER BY a.ts DESC, a.id ASC LIMIT ?",
            params + [limit],
        ).fetchall()
        out = []
        for (assertion_id,) in rows:
            stored = conn.execute("SELECT json FROM assertions WHERE id = ?", (assertion_id,)).fetchone()
            if not stored:
                continue
            record = Assertion.model_validate_json(stored[0])
            computed = conn.execute(
                "SELECT status FROM assertion_status WHERE id = ?", (assertion_id,)
            ).fetchone()[0]
            data = record.model_dump()
            data["status"] = computed
            out.append(data)
        return {"assertions": out}
    finally:
        conn.close()


# ---------------------------------------------------------------- timeline

def _period_expr(granularity: str) -> str:
    ts = "s.first_seen_at"
    if granularity == "day":
        expr = f"substr({ts}, 1, 10)"
    elif granularity == "month":
        expr = f"substr({ts}, 1, 7)"
    elif granularity == "quarter":
        expr = f"substr({ts}, 1, 4) || '-Q' || ((CAST(substr({ts}, 6, 2) AS INTEGER) - 1) / 3 + 1)"
    elif granularity == "year":
        expr = f"substr({ts}, 1, 4)"
    else:
        raise ValueError("granularity must be day, month, quarter or year")
    return f"CASE WHEN {ts} IS NULL THEN 'undated' ELSE {expr} END"


def _member_clause() -> str:
    return (
        "EXISTS (SELECT 1 FROM assertion_refs rs JOIN assertions a ON a.id = rs.assertion"
        " JOIN assertion_refs ro ON ro.assertion = a.id AND ro.role = 'object'"
        " JOIN assertion_status st ON st.id = a.id"
        " WHERE rs.role = 'subject' AND rs.ref = s.id AND a.type = 'handle_member'"
        " AND ro.ref = ? AND st.status NOT IN ('rejected','superseded'))"
    )


def timeline(query=None, handle_id=None, granularity="month", channels=None) -> dict:
    conn = _open()
    try:
        period = _period_expr(granularity)
        base = "s.is_canonical = 1 AND s.author = 'self' AND s.in_current = 1 AND s.on_main_path = 1"
        params: list = []
        if channels:
            base += f" AND s.channel IN ({','.join('?' for _ in channels)})"
            params.extend(channels)

        totals: dict[str, int] = {}
        per_channel: dict[str, dict[str, int]] = {}
        precision_by_period: dict[str, str] = {}
        for row in conn.execute(
            f"SELECT {period} AS period, s.channel, t.precision, COUNT(*) FROM spans s"
            " JOIN traces t ON t.id = s.trace"
            f" WHERE {base} GROUP BY 1, 2, 3 ORDER BY 1, 2, 3",
            params,
        ):
            totals[row[0]] = totals.get(row[0], 0) + row[3]
            per_channel.setdefault(row[0], {})[row[1]] = row[3]
            rank = projection.PRECISION_RANK.get(row[2], 4)
            current = projection.PRECISION_RANK.get(precision_by_period.get(row[0], "exact"), 0)
            if rank > current:
                precision_by_period[row[0]] = row[2]

        tokens = _tokens(query) if query else []
        matched: dict[str, int] = {}
        if tokens or handle_id:
            where = base
            match_params = list(params)
            join = ""
            if tokens:
                join = " JOIN spans_fts ON spans_fts.span_id = s.id"
                where += " AND spans_fts MATCH ?"
                match_params.append(" OR ".join(f'"{token}"' for token in tokens))
            if handle_id:
                where += " AND " + _member_clause()
                match_params.append(handle_id)
            for row in conn.execute(
                f"SELECT {period} AS period, COUNT(*) FROM spans s{join}"
                f" WHERE {where} GROUP BY 1 ORDER BY 1",
                match_params,
            ):
                matched[row[0]] = row[1]
        else:
            matched = dict(totals)

        rows = []
        for period_key in sorted(set(totals) | set(matched)):
            total = totals.get(period_key, 0)
            hits = matched.get(period_key, 0)
            precision = precision_by_period.get(period_key, "unknown")
            rows.append(
                {
                    "period": period_key,
                    "matching": hits,
                    "total": total,
                    "ratio": (hits / total) if total else 0.0,
                    "channels": per_channel.get(period_key, {}),
                    "precision": precision,
                    "low_precision": projection.PRECISION_RANK.get(precision, 4) > 0,
                }
            )
        return {
            "periods": rows,
            "scope": _scope(
                {"query": query, "handle_id": handle_id, "granularity": granularity,
                 "channels": list(channels) if channels else None}
            ),
        }
    finally:
        conn.close()


# ---------------------------------------------------------------- coverage

def coverage(time_from=None, time_to=None) -> dict:
    store = Store(_home())
    conn = _open()
    try:
        clauses, params = [], []
        if time_from:
            clauses.append("month >= ?")
            params.append(time_from[:7])
        if time_to:
            clauses.append("month <= ?")
            params.append(time_to[:7])
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        monthly = [
            dict(row)
            for row in conn.execute(
                "SELECT channel, month, traces, self_traces, self_chars FROM coverage_monthly"
                f"{where} ORDER BY channel, month",
                params,
            )
        ]
        ranges = [
            {"channel": row[0], "first": row[1], "last": row[2]}
            for row in conn.execute(
                "SELECT channel, MIN(expressed_at), MAX(expressed_at) FROM traces"
                " WHERE expressed_at IS NOT NULL GROUP BY channel ORDER BY channel"
            )
        ]
        canonical_ids = [row[0] for row in conn.execute("SELECT id FROM spans WHERE is_canonical = 1")]
        unembedded = sum(1 for sid in canonical_ids if sid not in _embedded_keys(_home()))
        unprocessed = {}
        for agent in ("extract-1", "link-1"):
            unprocessed[agent] = conn.execute(
                "SELECT COUNT(*) FROM (SELECT DISTINCT s.trace FROM spans s"
                " WHERE s.is_canonical = 1 AND s.author = 'self'"
                " AND NOT EXISTS (SELECT 1 FROM processed p"
                "                 WHERE p.agent = ? AND p.unit = 'trace:' || s.trace))",
                (agent,),
            ).fetchone()[0]
        pending_consolidation = len(projection.pending_handles(conn))
    finally:
        conn.close()

    gaps_path = _home() / "known_gaps.md"
    known_gaps = gaps_path.read_text(encoding="utf-8") if gaps_path.exists() else ""
    return {
        "coverage_monthly": monthly,
        "channel_ranges": ranges,
        "known_gaps": known_gaps,
        "unprocessed": unprocessed,
        "pending_consolidation": pending_consolidation,
        "unembedded": unembedded,
        "scope": _scope({"time_from": time_from, "time_to": time_to}),
    }


def _embedded_keys(home: Path) -> set[str]:
    path = embed.db_path(home)
    if not path.exists():
        return set()
    conn = sqlite3.connect(path)
    try:
        return {row[0] for row in conn.execute("SELECT key FROM emb")}
    finally:
        conn.close()


# ---------------------------------------------------------------- propose

def propose(assertion: dict, client="unknown") -> dict:
    store = Store(_home())
    data = dict(assertion)
    by_model = data.get("model")
    data["by"] = {"kind": "agent", "agent": f"mcp:{client}", "model": by_model}
    for key in ("model", "id", "ts", "vocab_version"):
        data.pop(key, None)
    data["id"] = ids.new_id("as_")
    data["ts"] = ids.utc_now()
    data["supersedes"] = None
    vocab = validator.load_vocab(store.home)
    data["vocab_version"] = str(vocab.get("version", "1"))

    minted: dict[str, str] = {}
    if data.get("type") == "handle_label" and isinstance(data.get("subject"), list):
        # A17: hd_new / hd_new:<slug> sentinels, repeatable and each minted once.
        subject = []
        for ref in data["subject"]:
            if isinstance(ref, str) and (ref == "hd_new" or ref.startswith("hd_new:")):
                minted.setdefault(ref, ids.new_id("hd_"))
                subject.append(minted[ref])
            else:
                subject.append(ref)
        data["subject"] = subject

    try:
        record = Assertion.model_validate(data)
    except ValidationError as exc:
        return {"ok": False, "violations": [str(exc)]}

    ctx = validator.context_from_store(store)
    violations, lint = validator.validate(record, ctx)
    if violations:
        return {"ok": False, "violations": violations}
    record.lint = lint
    store.append("assertions", [record])
    projection.ingest([record], store.home)
    store.commit("mcp propose")
    return {"ok": True, "id": record.id, "lint": lint, "minted_handles": minted}


# ---------------------------------------------------------------- wrappers

mcp = FastMCP("cog", instructions=INSTRUCTIONS)


@mcp.tool(name="search")
def search_tool(
    query: str | None = None, mode: str = "hybrid", author: str = "self",
    kinds: list[str] | None = None, channels: list[str] | None = None,
    time_from: str | None = None, time_to: str | None = None,
    handle_id: str | None = None, include_noncurrent: bool = False,
    include_side_branches: bool = False, limit: int = 20, seed: int = 0,
    at_or_before: str | None = None, exclude_spans: list[str] | None = None,
) -> dict:
    return search(query, mode, author, kinds, channels, time_from, time_to, handle_id,
                  include_noncurrent, include_side_branches, limit, seed,
                  at_or_before, exclude_spans)


@mcp.tool(name="context")
def context_tool(id: str, window: int = 2) -> dict:
    return context(id, window)


@mcp.tool(name="document")
def document_tool(document_id: str, diff: bool = False, max_chars: int = 20000) -> dict:
    return document(document_id, diff, max_chars)


@mcp.tool(name="handles")
def handles_tool(query: str | None = None, handle_id: str | None = None, limit: int = 50) -> dict:
    return handles(query, handle_id, limit)


@mcp.tool(name="assertions")
def assertions_tool(
    about: str | None = None, type: str | None = None, predicate: str | None = None,
    status: str | None = None, include_rejected: bool = False, limit: int = 50,
) -> dict:
    return assertions(about, type, predicate, status, include_rejected, limit)


@mcp.tool(name="timeline")
def timeline_tool(query: str | None = None, handle_id: str | None = None,
                  granularity: str = "month", channels: list[str] | None = None) -> dict:
    return timeline(query, handle_id, granularity, channels)


@mcp.tool(name="coverage")
def coverage_tool(time_from: str | None = None, time_to: str | None = None) -> dict:
    return coverage(time_from, time_to)


@mcp.tool(name="propose")
def propose_tool(assertion: dict, client: str = "unknown") -> dict:
    return propose(assertion, client)


@mcp.prompt(name="investigate")
def investigate(question: str) -> str:
    return INVESTIGATE_PROMPT.replace("{question}", question)


def run() -> None:
    mcp.run(transport="stdio")
