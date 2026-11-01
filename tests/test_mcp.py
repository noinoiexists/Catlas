"""Test 12: MCP tool functions — propose forces agent authorship, coverage shows
known_gaps.md, timeline returns denominators."""

import asyncio
import shutil
import sqlite3
from pathlib import Path

from cog.importers.vault import import_vault
from cog.mcp_server import coverage, mcp, propose, timeline
from cog.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def _setup(fresh_home, tmp_path):
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES / "vault", vault)
    import_vault(Store(fresh_home), vault)
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    row = conn.execute(
        "SELECT id, text FROM spans WHERE author = 'self' ORDER BY first_seen_at, id LIMIT 1"
    ).fetchone()
    conn.close()
    return row


def test_propose_forces_agent_and_drops_supersedes(fresh_home, tmp_path):
    span_id, text = _setup(fresh_home, tmp_path)
    result = propose(
        {
            "type": "unit",
            "level": "record",
            "predicate": "idea",
            "subject": [span_id],
            "evidence": [{"span": span_id, "quote": text[:40]}],
            "by": {"kind": "user"},
            "model": "some-model",
            "supersedes": "as_old",
        },
        client="tester",
    )
    assert result["ok"] is True
    stored = [a for a in Store(fresh_home).iter_assertions() if a.id == result["id"]][0]
    assert stored.by.kind == "agent"
    assert stored.by.agent == "mcp:tester"
    assert stored.by.model == "some-model"
    assert stored.supersedes is None
    assert stored.vocab_version == "1"


def test_propose_rejects_a_fabricated_quote(fresh_home, tmp_path):
    span_id, _text = _setup(fresh_home, tmp_path)
    result = propose(
        {
            "type": "unit",
            "level": "record",
            "predicate": "idea",
            "subject": [span_id],
            "evidence": [{"span": span_id, "quote": "a quote that is not there"}],
        },
        client="tester",
    )
    assert result["ok"] is False
    assert any(v.startswith("V2") for v in result["violations"])


def test_propose_mints_repeatable_sentinels(fresh_home, tmp_path):
    span_id, text = _setup(fresh_home, tmp_path)
    result = propose(
        {
            "type": "handle_label",
            "level": "record",
            "predicate": "idea",
            "subject": ["hd_new:first", "hd_new:second"],
            "label": "memory as a filter",
            "evidence": [{"span": span_id, "quote": text[:40]}],
        },
        client="tester",
    )
    assert result["ok"] is True
    minted = result["minted_handles"]
    assert set(minted) == {"hd_new:first", "hd_new:second"}
    assert len(set(minted.values())) == 2
    stored = [a for a in Store(fresh_home).iter_assertions() if a.id == result["id"]][0]
    assert set(stored.subject) == set(minted.values())


def test_coverage_includes_known_gaps(fresh_home, tmp_path):
    _setup(fresh_home, tmp_path)
    result = coverage()
    assert "Chat history before" in result["known_gaps"]
    assert result["coverage_monthly"]
    assert result["scope"]["note"].startswith("Results cover only captured traces.")
    assert set(result["unprocessed"]) == {"extract-1", "link-1"}


def test_timeline_returns_denominators(fresh_home, tmp_path):
    _setup(fresh_home, tmp_path)
    result = timeline(query="memory")
    assert result["periods"]
    assert any(period["matching"] > 0 for period in result["periods"])
    for period in result["periods"]:
        assert period["total"] >= period["matching"]
        if period["total"]:
            assert period["ratio"] == period["matching"] / period["total"]


def test_all_eight_tools_are_registered():
    tools = asyncio.run(mcp.list_tools())
    assert {tool.name for tool in tools} == {
        "search", "context", "document", "handles", "assertions", "timeline", "coverage", "propose",
    }
