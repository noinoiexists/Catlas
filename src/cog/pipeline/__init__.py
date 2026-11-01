"""Shared index queries for the processing pipeline."""

from __future__ import annotations

import sqlite3
from pathlib import Path


def index_conn(home: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(Path(home) / "derived" / "index.sqlite")
    conn.row_factory = sqlite3.Row
    return conn


def self_spans(home: Path, trace_id: str) -> list[dict]:
    conn = index_conn(home)
    try:
        rows = conn.execute(
            "SELECT s.id, s.text, s.seq, s.first_seen_at, s.document, t.document_title"
            " FROM spans s JOIN traces t ON t.id = s.trace"
            " WHERE s.trace = ? AND s.is_canonical = 1 AND s.author = 'self' ORDER BY s.seq",
            (trace_id,),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def trace_spans(home: Path, trace_id: str) -> list[dict]:
    conn = index_conn(home)
    try:
        rows = conn.execute(
            "SELECT id, text, seq FROM spans WHERE trace = ? ORDER BY seq", (trace_id,)
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def judged_pairs(home: Path) -> set[tuple[str, str]]:
    conn = index_conn(home)
    try:
        return {(a, b) for a, b in conn.execute("SELECT a, b FROM judged_pairs")}
    finally:
        conn.close()


def handle_rows(home: Path) -> list[dict]:
    conn = index_conn(home)
    try:
        rows = conn.execute(
            "SELECT handle, label, kind FROM handle_labels ORDER BY handle"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def member_spans(home: Path, handle_id: str, limit: int = 3) -> list[dict]:
    conn = index_conn(home)
    try:
        rows = conn.execute(
            "SELECT DISTINCT s.id, s.text, s.first_seen_at, s.document, t.document_title"
            " FROM assertions a"
            " JOIN assertion_refs rs ON rs.assertion = a.id AND rs.role = 'subject'"
            " JOIN assertion_refs ro ON ro.assertion = a.id AND ro.role = 'object'"
            " JOIN assertion_status st ON st.id = a.id"
            " JOIN spans s ON s.id = rs.ref"
            " JOIN traces t ON t.id = s.trace"
            " WHERE a.type = 'handle_member' AND ro.ref = ?"
            " AND st.status NOT IN ('rejected','superseded')"
            " ORDER BY s.first_seen_at, s.id LIMIT ?",
            (handle_id, limit),
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


def identity_linked(home: Path, a_id: str, b_id: str) -> bool:
    conn = index_conn(home)
    try:
        row = conn.execute(
            "SELECT 1 FROM assertions a WHERE a.type = 'handle_identity'"
            " AND EXISTS (SELECT 1 FROM assertion_refs x WHERE x.assertion = a.id"
            "             AND x.role = 'subject' AND x.ref IN (?, ?))"
            " AND EXISTS (SELECT 1 FROM assertion_refs y WHERE y.assertion = a.id"
            "             AND y.role = 'object' AND y.ref IN (?, ?)) LIMIT 1",
            (a_id, b_id, a_id, b_id),
        ).fetchone()
        return row is not None
    finally:
        conn.close()
