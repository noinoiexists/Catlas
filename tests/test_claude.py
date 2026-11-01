"""Test 4: Claude import — 4 traces and the correct parent chain."""

from pathlib import Path

from cog.importers.claude import import_claude
from cog.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "claude" / "conversations.json"


def test_claude_import(fresh_home):
    counts = import_claude(Store(fresh_home), FIXTURE)
    assert counts["new"] == 4
    assert counts["attachments"] == 1
    traces = {t.locator: t for t in Store(fresh_home).iter_traces()}
    assert set(traces) == {"m1", "m2", "m3", "m4"}

    assert traces["m1"].parent is None
    assert traces["m2"].parent == traces["m1"].id  # no parent_message_uuid: previous
    assert traces["m3"].parent == traces["m2"].id
    assert traces["m4"].parent == traces["m3"].id

    assert traces["m1"].role == "self"
    assert traces["m2"].role == "ai_assistant"
    assert traces["m2"].text == "Some say so."  # falls back to top-level text
    assert traces["m3"].text == "What about this image?"
    assert traces["m1"].expressed_at == "2024-01-01T10:00:00Z"
    assert traces["m1"].kind == "chat_message"
    assert traces["m1"].document == "claude:claude-1"
    assert traces["m1"].document_title == "Notes on attention"


def test_claude_reimport_is_idempotent(fresh_home):
    import_claude(Store(fresh_home), FIXTURE)
    counts = import_claude(Store(fresh_home), FIXTURE)
    assert counts["new"] == 0
    assert counts["existing"] == 4
