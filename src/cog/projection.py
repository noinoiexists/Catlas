"""SQLite projection: `derived/index.sqlite` (PLAN §9).

`rebuild` deletes the index and ingests every canonical record; `ingest` uses
the same insert + derive code path, so incremental and rebuilt indexes are
identical.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path

from . import config as config_mod
from . import ids, validator
from .models import Adjudication, Assertion, RunRecord, Span, Trace
from .store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS traces(id TEXT PRIMARY KEY, kind, channel, document, document_title, locator, parent,
  role, on_main_path INT, expressed_at, precision, refers_to_time, recorded_at, capture_mode,
  source_blob, text, meta_json);
CREATE TABLE IF NOT EXISTS spans(id TEXT PRIMARY KEY, trace, document, seq INT, start INT, "end" INT, text,
  author, text_sha, channel, kind, on_main_path INT, expressed_at,
  canonical_id TEXT, is_canonical INT, in_current INT, first_seen_at TEXT);
CREATE VIRTUAL TABLE IF NOT EXISTS spans_fts USING fts5(span_id UNINDEXED, text, tokenize='porter unicode61');
CREATE TABLE IF NOT EXISTS assertions(id TEXT PRIMARY KEY, ts, by_kind, agent, model, run, level, type, predicate,
  subtype, grade, confidence REAL, gloss, label, supersedes, origin_key TEXT, json);
CREATE TABLE IF NOT EXISTS assertion_refs(assertion, role, ref, quote);
CREATE TABLE IF NOT EXISTS adjudications(id TEXT PRIMARY KEY, ts, target, verdict, note, replacement);
CREATE TABLE IF NOT EXISTS edges(src, dst, kind);
CREATE TABLE IF NOT EXISTS processed(agent TEXT, unit TEXT, run TEXT, ts TEXT, PRIMARY KEY(agent, unit));
CREATE TABLE IF NOT EXISTS judged_pairs(a TEXT, b TEXT, PRIMARY KEY(a, b));
CREATE TABLE IF NOT EXISTS consolidated(handle TEXT, fingerprint TEXT, run TEXT, ts TEXT,
  PRIMARY KEY(handle, fingerprint));
CREATE INDEX IF NOT EXISTS idx_spans_document ON spans(document);
CREATE INDEX IF NOT EXISTS idx_spans_canonical ON spans(canonical_id);
CREATE INDEX IF NOT EXISTS idx_refs_ref ON assertion_refs(ref);
CREATE INDEX IF NOT EXISTS idx_refs_assertion ON assertion_refs(assertion);
CREATE INDEX IF NOT EXISTS idx_adj_target ON adjudications(target);
CREATE INDEX IF NOT EXISTS idx_assertions_supersedes ON assertions(supersedes);
CREATE INDEX IF NOT EXISTS idx_assertions_origin ON assertions(origin_key);
CREATE INDEX IF NOT EXISTS idx_edges_src ON edges(src);
CREATE INDEX IF NOT EXISTS idx_edges_dst ON edges(dst);

CREATE VIEW IF NOT EXISTS assertion_status AS
SELECT a.id,
  CASE WHEN EXISTS (SELECT 1 FROM assertions b WHERE b.supersedes = a.id) THEN 'superseded'
  ELSE COALESCE((SELECT CASE d.verdict WHEN 'endorse' THEN 'endorsed' WHEN 'reject' THEN 'rejected'
                        WHEN 'refine' THEN 'refined' ELSE 'unsure' END
                 FROM adjudications d WHERE d.target = a.id ORDER BY d.ts DESC LIMIT 1), 'proposed')
  END AS status
FROM assertions a;

CREATE VIEW IF NOT EXISTS handle_labels AS
SELECT r.ref AS handle, a.label, a.predicate AS kind, a.ts, a.id AS assertion
FROM assertions a JOIN assertion_refs r ON r.assertion = a.id AND r.role = 'subject'
JOIN assertion_status s ON s.id = a.id
WHERE a.type = 'handle_label' AND s.status NOT IN ('rejected', 'superseded')
  AND a.ts = (SELECT MAX(a2.ts) FROM assertions a2 JOIN assertion_refs r2 ON r2.assertion = a2.id
              JOIN assertion_status s2 ON s2.id = a2.id
              WHERE a2.type = 'handle_label' AND r2.ref = r.ref AND s2.status NOT IN ('rejected','superseded'));

CREATE VIEW IF NOT EXISTS coverage_monthly AS
SELECT t.channel, substr(t.expressed_at, 1, 7) AS month, COUNT(*) AS traces,
  SUM(t.role = 'self') AS self_traces, SUM(CASE WHEN t.role = 'self' THEN length(t.text) END) AS self_chars
FROM traces t GROUP BY 1, 2;
"""

_LINK = re.compile(r"\[\[([^\]|#]+)(?:[|#][^\]]*)?\]\]")

# A16: the single definition of "active". Used by search(handle_id), member counts,
# date ranges, views, A7 exclusion and A12 fingerprints.
ACTIVE_STATUSES = ("proposed", "endorsed", "refined", "unsure")
ACTIVE_SQL = "status IN ('proposed','endorsed','refined','unsure')"

# A13: one ordering key everywhere. exact=0 day=1 approx=2 month=3 unknown=4.
PRECISION_RANK = {"exact": 0, "day": 1, "approx": 2, "month": 3, "unknown": 4}


def active_sql(alias: str = "s") -> str:
    return f"{alias}.status IN ('{ACTIVE_STATUSES[0]}','{ACTIVE_STATUSES[1]}'," \
           f"'{ACTIVE_STATUSES[2]}','{ACTIVE_STATUSES[3]}')"


def precision_case(alias: str) -> str:
    return (
        f"CASE {alias}.precision WHEN 'exact' THEN 0 WHEN 'day' THEN 1 WHEN 'approx' THEN 2 "
        f"WHEN 'month' THEN 3 ELSE 4 END"
    )


def trace_order(alias: str = "t") -> str:
    return f"COALESCE({alias}.expressed_at, ''), {precision_case(alias)}, {alias}.id"


def span_order(t_alias: str = "t", s_alias: str = "s") -> str:
    return (
        f"COALESCE({t_alias}.expressed_at, ''), {precision_case(t_alias)}, "
        f"{t_alias}.id, {s_alias}.seq, {s_alias}.id"
    )


def index_path(home: Path) -> Path:
    return Path(home) / "derived" / "index.sqlite"


def connect(home: Path) -> sqlite3.Connection:
    path = index_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    columns = {row[1] for row in conn.execute("PRAGMA table_info(processed)")}
    if "unit" not in columns:
        conn.close()
        raise RuntimeError(
            "derived/index.sqlite uses the pre-A11 schema; run `cog rebuild` to regenerate it"
        )
    return conn


# ---------------------------------------------------------------- inserts

def ingest(records: list, home: Path | None = None) -> None:
    if not records:
        return
    # DECISION: `home` defaults to $COG_HOME; writers pass their store's home explicitly.
    home = Path(home) if home is not None else config_mod.load().home
    conn = connect(home)
    try:
        affected_traces: set[str] = set()
        affected_docs: set[str] = set()
        with conn:
            for rec in records:
                if isinstance(rec, Trace):
                    _insert_trace(conn, rec)
                    affected_traces.add(rec.id)
                    affected_docs.add(rec.document)
                elif isinstance(rec, Span):
                    _insert_span(conn, rec)
                    affected_traces.add(rec.trace)
                    affected_docs.add(rec.document)
                elif isinstance(rec, Assertion):
                    _insert_assertion(conn, rec)
                elif isinstance(rec, Adjudication):
                    conn.execute(
                        "INSERT OR REPLACE INTO adjudications(id, ts, target, verdict, note, replacement)"
                        " VALUES (?,?,?,?,?,?)",
                        (rec.id, rec.ts, rec.target, rec.verdict, rec.note, rec.replacement),
                    )
                elif isinstance(rec, RunRecord):
                    _insert_run(conn, rec)

            for document in sorted(affected_docs):
                _derive_document(conn, document)
            if affected_traces:
                _derive_edges(conn, affected_traces, affected_docs)
    finally:
        conn.close()


def _insert_trace(conn: sqlite3.Connection, t: Trace) -> None:
    import json

    conn.execute(
        "INSERT OR REPLACE INTO traces(id, kind, channel, document, document_title, locator, parent,"
        " role, on_main_path, expressed_at, precision, refers_to_time, recorded_at, capture_mode,"
        " source_blob, text, meta_json) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            t.id,
            t.kind,
            t.channel,
            t.document,
            t.document_title,
            t.locator,
            t.parent,
            t.role,
            int(t.on_main_path),
            t.expressed_at,
            t.expressed_at_precision,
            t.refers_to_time,
            t.recorded_at,
            t.capture_mode,
            t.source_blob,
            t.text,
            json.dumps(t.meta, sort_keys=True),
        ),
    )


def _insert_span(conn: sqlite3.Connection, s: Span) -> None:
    row = conn.execute(
        "SELECT channel, kind, on_main_path, expressed_at FROM traces WHERE id=?", (s.trace,)
    ).fetchone()
    channel, kind, on_main_path, expressed_at = row if row else (None, None, 1, None)
    conn.execute(
        "INSERT OR REPLACE INTO spans(id, trace, document, seq, start, \"end\", text, author, text_sha,"
        " channel, kind, on_main_path, expressed_at, canonical_id, is_canonical, in_current, first_seen_at)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,NULL,0,1,NULL)",
        (
            s.id,
            s.trace,
            s.document,
            s.seq,
            s.start,
            s.end,
            s.text,
            s.author,
            s.text_sha,
            channel,
            kind,
            on_main_path,
            expressed_at,
        ),
    )


def _insert_assertion(conn: sqlite3.Connection, a: Assertion) -> None:
    conn.execute(
        "INSERT OR REPLACE INTO assertions(id, ts, by_kind, agent, model, run, level, type, predicate,"
        " subtype, grade, confidence, gloss, label, supersedes, origin_key, json)"
        " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (
            a.id,
            a.ts,
            a.by.kind,
            a.by.agent,
            a.by.model,
            a.by.run,
            a.level,
            a.type,
            a.predicate,
            a.subtype,
            a.grade,
            a.confidence,
            a.gloss,
            a.label,
            a.supersedes,
            validator.origin_key_v1(a),
            a.model_dump_json(),
        ),
    )
    conn.execute("DELETE FROM assertion_refs WHERE assertion=?", (a.id,))
    rows = [(a.id, "subject", ref, None) for ref in a.subject]
    rows += [(a.id, "object", ref, None) for ref in a.object]
    rows += [(a.id, "evidence", e.span, e.quote) for e in a.evidence]
    if a.counter_evidence:
        rows += [(a.id, "counter", e.span, e.quote) for e in a.counter_evidence.spans]
    conn.executemany(
        "INSERT INTO assertion_refs(assertion, role, ref, quote) VALUES (?,?,?,?)", rows
    )


def canonical_pair(a: str, b: str) -> tuple[str, str]:
    return (a, b) if a <= b else (b, a)


_INFRA_ERROR_PREFIXES = (
    "APIStatusError",
    "APIConnectionError",
    "APITimeoutError",
    "RateLimitError",
    "AuthenticationError",
    "PermissionDeniedError",
    "NotFoundError",
    "BadRequestError",
    "InternalServerError",
    "LLMError",
)


def item_failed(record: RunRecord) -> bool:
    """True when the LLM call itself failed, so the unit was not actually processed.

    Such an item must stay pending; otherwise a quota outage (HTTP 402) silently
    marks thousands of traces as processed with no assertions.
    """
    if record.usage.get("failed"):
        return True
    return any(error.startswith(_INFRA_ERROR_PREFIXES) for error in record.errors)


def _active_label(conn: sqlite3.Connection, handle: str) -> dict | None:
    row = conn.execute(
        "SELECT label, kind, ts, assertion FROM handle_labels WHERE handle = ?"
        " ORDER BY ts DESC, assertion ASC LIMIT 1",
        (handle,),
    ).fetchone()
    if row is None:
        return None
    return {"label": row[0], "kind": row[1], "ts": row[2], "assertion": row[3]}


def handle_fingerprint(conn: sqlite3.Connection, handle: str) -> str | None:
    """A12: sha256(label_sha(h) + "|" + sorted active member span ids)."""
    label = _active_label(conn, handle)
    if label is None or label["label"] is None:
        return None
    label_sha = ids.sha(ids.normalize(label["label"]))
    members = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT rs.ref FROM assertions a"
            " JOIN assertion_refs rs ON rs.assertion = a.id AND rs.role = 'subject'"
            " JOIN assertion_refs ro ON ro.assertion = a.id AND ro.role = 'object'"
            " JOIN assertion_status st ON st.id = a.id"
            f" WHERE a.type = 'handle_member' AND ro.ref = ? AND {active_sql('st')}"
            " ORDER BY rs.ref",
            (handle,),
        )
    ]
    return ids.sha(label_sha + "|" + ",".join(sorted(members)))


def pending_handles(conn: sqlite3.Connection) -> list[dict]:
    """A12: handles with an active label whose current fingerprint is not consolidated."""
    handles = [
        row[0]
        for row in conn.execute(
            "SELECT DISTINCT r.ref FROM assertions a"
            " JOIN assertion_refs r ON r.assertion = a.id AND r.role = 'subject'"
            " JOIN assertion_status s ON s.id = a.id"
            f" WHERE a.type = 'handle_label' AND {active_sql('s')} ORDER BY r.ref"
        )
    ]
    pending = []
    for handle in handles:
        fingerprint = handle_fingerprint(conn, handle)
        if fingerprint is None:
            continue
        seen = conn.execute(
            "SELECT 1 FROM consolidated WHERE handle = ? AND fingerprint = ?",
            (handle, fingerprint),
        ).fetchone()
        if seen:
            continue
        label = _active_label(conn, handle)
        pending.append(
            {"id": handle, "label": label["label"], "kind": label["kind"],
             "fingerprint": fingerprint}
        )
    return pending


def _insert_run(conn: sqlite3.Connection, r: RunRecord) -> None:
    if r.event != "item_done":
        return
    if not r.unit:
        return  # A11: item_done requires a unit
    if item_failed(r):
        # Keep the record for audit, but do not mark the unit processed, do not
        # record judged pairs (the model never judged them), and do not consolidate.
        return
    conn.execute(
        "INSERT OR REPLACE INTO processed(agent, unit, run, ts) VALUES (?,?,?,?)",
        (r.agent, r.unit, r.run, r.ts),
    )
    for pair in sorted({canonical_pair(a, b) for a, b in r.judged_pairs}):
        conn.execute("INSERT OR IGNORE INTO judged_pairs(a, b) VALUES (?,?)", pair)
    if r.agent == "consolidate-1" and r.unit.startswith("handle:"):
        handle = r.unit[len("handle:"):]
        # The item_done carries the fingerprint it consolidated, so a rebuild reproduces
        # the same consolidated row even if members changed afterwards.
        fingerprint = r.usage.get("fingerprint") or handle_fingerprint(conn, handle)
        if fingerprint:
            conn.execute(
                "INSERT OR IGNORE INTO consolidated(handle, fingerprint, run, ts) VALUES (?,?,?,?)",
                (handle, fingerprint, r.run, r.ts),
            )


# ---------------------------------------------------------------- derived

def _latest_trace(conn: sqlite3.Connection, document: str) -> str | None:
    ids = [
        r[0]
        for r in conn.execute(
            f"SELECT id FROM traces WHERE document=? ORDER BY {trace_order('traces')}",
            (document,),
        )
    ]
    if not ids:
        return None
    parents = {r[0] for r in conn.execute(
        "SELECT parent FROM traces WHERE document=? AND parent IS NOT NULL", (document,)
    )}
    heads = [tid for tid in ids if tid not in parents]
    return (heads or ids)[-1]


def _derive_document(conn: sqlite3.Connection, document: str) -> None:
    rows = conn.execute(
        'SELECT s.id, s.text_sha, s.seq, s.text, t.expressed_at, t.id FROM spans s'
        f" JOIN traces t ON t.id = s.trace WHERE s.document = ? ORDER BY {span_order('t', 's')}",
        (document,),
    ).fetchall()
    canonical: dict[str, tuple[str, str | None]] = {}
    for sid, text_sha, _seq, _text, expressed_at, _tid in rows:
        if text_sha not in canonical:
            canonical[text_sha] = (sid, expressed_at)

    current_sha: set[str] | None = None
    if document.startswith("vault:"):
        latest = _latest_trace(conn, document)
        current_sha = {
            r[0] for r in conn.execute("SELECT text_sha FROM spans WHERE trace=?", (latest,))
        } if latest else set()

    updates = []
    fts: list[tuple[str, str]] = []
    for sid, text_sha, _seq, text, _expressed_at, _tid in rows:
        canonical_id, first_seen_at = canonical[text_sha]
        is_canonical = 1 if sid == canonical_id else 0
        in_current = 1 if current_sha is None or text_sha in current_sha else 0
        updates.append((canonical_id, is_canonical, in_current, first_seen_at, sid))
        if is_canonical:
            fts.append((sid, text))
    conn.executemany(
        'UPDATE spans SET canonical_id=?, is_canonical=?, in_current=?, first_seen_at=? WHERE id=?',
        updates,
    )
    conn.execute(
        "DELETE FROM spans_fts WHERE span_id IN (SELECT id FROM spans WHERE document=?)", (document,)
    )
    conn.executemany("INSERT INTO spans_fts(span_id, text) VALUES (?,?)", fts)


def _span_ids(conn: sqlite3.Connection, trace_id: str) -> list[str]:
    return [
        r[0]
        for r in conn.execute(
            "SELECT id FROM spans WHERE trace=? ORDER BY seq", (trace_id,)
        )
    ]


def _chunks(values, size: int = 400):
    values = list(values)
    for start in range(0, len(values), size):
        yield values[start : start + size]


def _delete_edges(conn: sqlite3.Connection, kind: str, ids) -> None:
    for chunk in _chunks(ids):
        marks = ",".join("?" for _ in chunk)
        conn.execute(
            f"DELETE FROM edges WHERE kind=? AND (src IN ({marks}) OR dst IN ({marks}))",
            [kind] + chunk + chunk,
        )


def _derive_edges(conn: sqlite3.Connection, affected_traces: set[str], affected_docs: set[str]) -> None:
    affected_spans: set[str] = set()
    for tid in sorted(affected_traces):
        affected_spans.update(_span_ids(conn, tid))

    # next_in_trace
    _delete_edges(conn, "next_in_trace", affected_spans)
    for tid in sorted(affected_traces):
        ids = _span_ids(conn, tid)
        conn.executemany(
            "INSERT INTO edges(src, dst, kind) VALUES (?,?,'next_in_trace')",
            [(a, b) for a, b in zip(ids, ids[1:])],
        )

    # revision_of (notes)
    _delete_edges(conn, "revision_of", affected_traces)
    for tid in sorted(affected_traces):
        row = conn.execute("SELECT parent FROM traces WHERE id=?", (tid,)).fetchone()
        if row and row[0]:
            conn.execute(
                "INSERT INTO edges(src, dst, kind) VALUES (?,?,'revision_of')", (tid, row[0])
            )

    # reply (chat): last span of the parent trace -> first span of the child
    _delete_edges(conn, "reply", affected_spans)
    children: set[tuple[str, str]] = set()
    for chunk in _chunks(affected_traces):
        marks = ",".join("?" for _ in chunk)
        rows = conn.execute(
            "SELECT id, parent FROM traces WHERE kind='chat_message'"
            f" AND (id IN ({marks}) OR parent IN ({marks}))",
            chunk + chunk,
        ).fetchall()
        children.update((row[0], row[1]) for row in rows)
    for child_id, parent_id in sorted(children):
        if not parent_id:
            continue
        parent_spans = _span_ids(conn, parent_id)
        child_spans = _span_ids(conn, child_id)
        if parent_spans and child_spans:
            conn.execute(
                "INSERT INTO edges(src, dst, kind) VALUES (?,?,'reply')",
                (parent_spans[-1], child_spans[0]),
            )

    # links_to (vault documents): edge src is a document id, not a trace id
    for chunk in _chunks(affected_docs):
        marks = ",".join("?" for _ in chunk)
        conn.execute(
            f"DELETE FROM edges WHERE kind='links_to' AND src IN ({marks})", chunk
        )
    stems: dict[str, str] = {}
    for (doc,) in conn.execute("SELECT DISTINCT document FROM traces WHERE document LIKE 'vault:%'"):
        rel = doc[len("vault:"):]
        stems[Path(rel).stem] = doc
    for document in sorted(affected_docs):
        if not document.startswith("vault:"):
            continue
        latest = _latest_trace(conn, document)
        if not latest:
            continue
        row = conn.execute("SELECT text FROM traces WHERE id=?", (latest,)).fetchone()
        text = row[0] if row else ""
        targets = []
        for match in _LINK.finditer(text):
            stem = Path(match.group(1).strip()).stem
            if stem in stems and stems[stem] != document:
                targets.append(stems[stem])
        conn.executemany(
            "INSERT INTO edges(src, dst, kind) VALUES (?,?,'links_to')",
            [(document, dst) for dst in sorted(set(targets))],
        )


# ---------------------------------------------------------------- rebuild

def rebuild(store: Store) -> dict:
    path = index_path(store.home)
    for suffix in ("", "-wal", "-shm"):
        p = Path(str(path) + suffix)
        if p.exists():
            p.unlink()
    conn = connect(store.home)
    conn.close()
    records: list = list(store.iter_traces())
    records += list(store.iter_spans())
    records += list(store.iter_assertions())
    records += list(store.iter_adjudications())
    records += list(store.iter_runs())
    ingest(records, store.home)
    return {"records": len(records)}


# ---------------------------------------------------------------- status

def status_report(store: Store) -> dict:
    conn = connect(store.home)
    try:
        by_channel_role = [
            {"channel": c, "role": r, "traces": n}
            for c, r, n in conn.execute(
                "SELECT channel, role, COUNT(*) FROM traces GROUP BY channel, role"
                " ORDER BY channel, role"
            )
        ]
        spans = conn.execute("SELECT COUNT(*) FROM spans").fetchone()[0]
        handles = conn.execute(
            "SELECT COUNT(DISTINCT r.ref) FROM assertion_refs r JOIN assertions a ON a.id=r.assertion"
            " WHERE r.role='subject' AND a.type='handle_label'"
        ).fetchone()[0]
        assertions = [
            {"type": t, "status": s, "n": n}
            for t, s, n in conn.execute(
                "SELECT a.type, s.status, COUNT(*) FROM assertions a"
                " JOIN assertion_status s ON s.id=a.id GROUP BY a.type, s.status"
                " ORDER BY a.type, s.status"
            )
        ]
        processed_by_agent = {
            agent: n
            for agent, n in conn.execute(
                "SELECT agent, COUNT(*) FROM processed GROUP BY agent ORDER BY agent"
            )
        }
        # A11/A12: per-trace agents count trace units; consolidate counts pending handles.
        agents = sorted(set(processed_by_agent) | {"extract-1", "link-1"})
        unprocessed = {
            agent: conn.execute(
                "SELECT COUNT(*) FROM (SELECT DISTINCT s.trace FROM spans s"
                " WHERE s.is_canonical=1 AND s.author='self'"
                " AND NOT EXISTS (SELECT 1 FROM processed p"
                "    WHERE p.agent=? AND p.unit='trace:' || s.trace))",
                (agent,),
            ).fetchone()[0]
            for agent in agents
        }
        canonical_ids = [
            r[0] for r in conn.execute("SELECT id FROM spans WHERE is_canonical=1")
        ]
        embedded = _embedded_keys(store.home)
        unembedded = sum(1 for sid in canonical_ids if sid not in embedded)
        errors: dict[str, int] = {}
        for run in store.iter_runs():
            if run.event == "item_done":
                for err in run.errors:
                    code = err.split(":", 1)[0].strip() or "other"
                    errors[code] = errors.get(code, 0) + 1
        unmapped = [
            {"label": label, "n": n}
            for label, n in conn.execute(
                "SELECT predicate, COUNT(*) FROM assertions WHERE type='unit'"
                " AND predicate LIKE 'unmapped:%' GROUP BY predicate"
                " ORDER BY COUNT(*) DESC, predicate ASC LIMIT 20"
            )
        ]
        pending = len(pending_handles(conn))
        return {
            "traces_by_channel_role": by_channel_role,
            "spans": spans,
            "handles": handles,
            "assertions_by_type_status": assertions,
            "processed_by_agent": processed_by_agent,
            "unprocessed": unprocessed,
            "pending_consolidation": pending,
            "unembedded": unembedded,
            "errors_by_code": dict(sorted(errors.items())),
            "unmapped_top": unmapped,
            "link_metrics": _link_metrics(store, conn),
        }
    finally:
        conn.close()


def _link_metrics(store: Store, conn: sqlite3.Connection) -> dict:
    """A23: mean candidates per span and pairs judged for the most recent link run."""
    starts = [
        record
        for record in store.iter_runs()
        if record.event == "run_start" and record.agent == "link-1"
    ]
    if not starts:
        return {"run": None, "pairs_judged": 0, "spans": 0, "mean_candidates_per_span": 0.0,
                "degraded": False}
    latest = max(starts, key=lambda record: (record.ts, record.id))
    run_id = latest.run or latest.id
    items = [
        record
        for record in store.iter_runs()
        if record.event == "item_done" and record.run == run_id
    ]
    pairs = sum(len(record.judged_pairs) for record in items)
    spans = 0
    for unit in sorted({record.unit for record in items if record.unit and record.unit.startswith("trace:")}):
        spans += conn.execute(
            "SELECT COUNT(*) FROM spans WHERE trace=? AND is_canonical=1 AND author='self'",
            (unit[len("trace:"):],),
        ).fetchone()[0]
    mean = pairs / spans if spans else 0.0
    return {
        "run": run_id,
        "pairs_judged": pairs,
        "spans": spans,
        "mean_candidates_per_span": mean,
        "degraded": spans > 0 and mean < 2,
    }


def _embedded_keys(home: Path) -> set[str]:
    path = Path(home) / "derived" / "embeddings.sqlite"
    if not path.exists():
        return set()
    conn = sqlite3.connect(path)
    try:
        return {r[0] for r in conn.execute("SELECT key FROM emb")}
    finally:
        conn.close()
