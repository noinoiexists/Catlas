"""Tests 6, 7, 9: rebuild determinism, incremental == rebuild, status view."""

import shutil
import sqlite3
from pathlib import Path

from cog import projection
from cog.importers.chatgpt import import_chatgpt
from cog.importers.claude import import_claude
from cog.importers.vault import import_vault
from cog.models import Adjudication, AgentRef, Assertion
from cog.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def dump(home):
    """Ordered dump of every logical table (FTS shadow tables excluded)."""
    conn = sqlite3.connect(Path(home) / "derived" / "index.sqlite")
    tables = [
        r[0]
        for r in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'spans_fts_%' ORDER BY name"
        )
    ]
    out = {}
    for name in tables:
        cols = [d[1] for d in conn.execute(f'PRAGMA table_info("{name}")')]
        order = ", ".join(f'"{c}"' for c in cols)
        out[name] = conn.execute(f'SELECT * FROM "{name}" ORDER BY {order}').fetchall()
    conn.close()
    return out


def seed(fresh_home, tmp_path):
    import_chatgpt(Store(fresh_home), FIXTURES / "chatgpt" / "conversations.json")
    import_claude(Store(fresh_home), FIXTURES / "claude" / "conversations.json")
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES / "vault", vault)
    import_vault(Store(fresh_home), vault)
    return vault


def test_rebuild_is_deterministic(fresh_home, tmp_path):
    seed(fresh_home, tmp_path)
    store = Store(fresh_home)
    projection.rebuild(store)
    first = dump(fresh_home)
    projection.rebuild(store)
    second = dump(fresh_home)
    assert first == second
    assert first["traces"] and first["spans"] and first["edges"]


def test_incremental_ingest_equals_full_rebuild(fresh_home, tmp_path):
    seed(fresh_home, tmp_path)  # importers ingest incrementally
    incremental = dump(fresh_home)
    projection.rebuild(Store(fresh_home))
    assert dump(fresh_home) == incremental


def _assertion(aid, ts, supersedes=None):
    return Assertion(
        id=aid,
        ts=ts,
        by=AgentRef(kind="agent", agent="extract-1"),
        level="record",
        type="unit",
        predicate="idea",
        subject=["sp_x"],
        supersedes=supersedes,
        vocab_version="1",
    )


def _adj(aid, ts, target, verdict, replacement=None):
    return Adjudication(id=aid, ts=ts, target=target, verdict=verdict, replacement=replacement)


def test_status_view(fresh_home):
    records = [
        _assertion("as_1", "2024-01-01T00:00:00Z"),
        _assertion("as_2", "2024-01-01T00:00:00Z"),
        _assertion("as_3", "2024-01-01T00:00:00Z"),
        _assertion("as_4", "2024-01-01T00:00:00Z"),
        _assertion("as_5", "2024-01-01T00:00:00Z"),
        _assertion("as_6", "2024-02-01T00:00:00Z", supersedes="as_5"),
        _adj("adj_1", "2024-01-02T00:00:00Z", "as_1", "endorse"),
        _adj("adj_2", "2024-01-02T00:00:00Z", "as_2", "reject"),
        _adj("adj_3", "2024-01-02T00:00:00Z", "as_3", "unsure"),
        _adj("adj_4", "2024-01-02T00:00:00Z", "as_4", "endorse"),
        _adj("adj_5", "2024-02-02T00:00:00Z", "as_4", "reject"),
        _adj("adj_6", "2024-02-02T00:00:00Z", "as_5", "refine", replacement="as_6"),
    ]
    projection.ingest(records, fresh_home)
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    status = dict(conn.execute("SELECT id, status FROM assertion_status ORDER BY id"))
    conn.close()
    assert status == {
        "as_1": "endorsed",
        "as_2": "rejected",
        "as_3": "unsure",
        "as_4": "rejected",  # latest adjudication wins
        "as_5": "superseded",  # refined away by as_6
        "as_6": "proposed",
    }
