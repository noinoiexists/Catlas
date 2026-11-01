"""Embedding cache `derived/embeddings.sqlite` (PLAN §10.1).

Embeddings are a cache: `cog rebuild` never touches this file.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path

import numpy as np

from . import config as config_mod
from . import ids
from .llm import get_llm
from .store import Store

SCHEMA = """
CREATE TABLE IF NOT EXISTS emb(key TEXT, model TEXT, text_sha TEXT, dim INT, vec BLOB,
  PRIMARY KEY(key, model));
"""


def db_path(home: Path) -> Path:
    return Path(home) / "derived" / "embeddings.sqlite"


def connect(home: Path) -> sqlite3.Connection:
    path = db_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path)
    conn.executescript(SCHEMA)
    return conn


def _normalized(vector) -> np.ndarray:
    arr = np.asarray(vector, dtype=np.float32)
    norm = float(np.linalg.norm(arr))
    return arr / norm if norm else arr


def span_input(
    document_title: str | None,
    first_seen_at: str | None,
    author: str,
    parent_text: str | None,
    text: str,
) -> str:
    lines = [
        f"{document_title or ''} | {first_seen_at[:10] if first_seen_at else 'undated'} | {author}"
    ]
    if parent_text is not None:
        lines.append(f"[Context: {parent_text[-300:]}]")
    lines.append(text)
    return "\n".join(lines)


def label_sha(label: str) -> str:
    return ids.sha(ids.normalize(label))


def embed_missing(store: Store, llm=None) -> dict:
    llm = llm or get_llm()
    home = store.home
    index = home / "derived" / "index.sqlite"
    if not index.exists():
        return {"spans": 0, "handles": 0, "calls": 0}

    idx = sqlite3.connect(index)
    try:
        span_rows = idx.execute(
            "SELECT s.id, s.text, s.text_sha, s.author, s.first_seen_at, s.trace, s.kind,"
            " t.document_title, t.parent FROM spans s JOIN traces t ON t.id=s.trace"
            " WHERE s.is_canonical=1 ORDER BY s.id"
        ).fetchall()
        handle_rows = idx.execute(
            "SELECT handle, label FROM handle_labels ORDER BY handle, ts"
        ).fetchall()
        parent_ids = {r[8] for r in span_rows if r[6] == "chat_message" and r[8]}
        parent_texts: dict[str, str] = {}
        for parent in parent_ids:
            row = idx.execute("SELECT text FROM traces WHERE id=?", (parent,)).fetchone()
            if row:
                parent_texts[parent] = row[0]
    finally:
        idx.close()

    handles = {handle: label for handle, label in handle_rows}  # latest label wins

    model = getattr(llm, "embed_model", None) or config_mod.load().embed_model
    if not model:
        # A20: unset embedding model is a supported, FTS-only mode.
        return {"spans": 0, "handles": 0, "calls": 0,
                "skipped": "no embedding model configured; semantic search disabled"}

    con = connect(home)
    try:
        existing = {
            key: text_sha
            for key, text_sha in con.execute(
                "SELECT key, text_sha FROM emb WHERE model=?", (model,)
            )
        }
        pending: list[tuple[str, str, str]] = []  # key, text_sha, input text
        for sid, text, text_sha, author, first_seen, _trace, kind, title, parent in span_rows:
            if existing.get(sid) == text_sha:
                continue
            parent_text = parent_texts.get(parent) if kind == "chat_message" else None
            pending.append(
                (sid, text_sha, span_input(title, first_seen, author, parent_text, text))
            )
        for handle, label in handles.items():
            key = f"hd:{handle}"
            digest = label_sha(label)
            if existing.get(key) == digest:
                continue
            pending.append((key, digest, label))

        calls = 0
        for start in range(0, len(pending), 64):
            batch = pending[start : start + 64]
            vectors = llm.embed([item[2] for item in batch])
            calls += 1
            with con:
                con.executemany(
                    "INSERT OR REPLACE INTO emb(key, model, text_sha, dim, vec) VALUES (?,?,?,?,?)",
                    [
                        (key, model, digest, len(vec), _normalized(vec).tobytes())
                        for (key, digest, _text), vec in zip(batch, vectors)
                    ],
                )
        return {
            "spans": sum(1 for k, _, _ in pending if not k.startswith("hd:")),
            "handles": sum(1 for k, _, _ in pending if k.startswith("hd:")),
            "calls": calls,
        }
    finally:
        con.close()


def load_vectors(home: Path, model: str) -> dict[str, np.ndarray]:
    path = db_path(home)
    if not path.exists():
        return {}
    conn = sqlite3.connect(path)
    try:
        rows = conn.execute(
            "SELECT key, dim, vec FROM emb WHERE model=?", (model,)
        ).fetchall()
    finally:
        conn.close()
    return {key: np.frombuffer(vec, dtype=np.float32, count=dim) for key, dim, vec in rows}
