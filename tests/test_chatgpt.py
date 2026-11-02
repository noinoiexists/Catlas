"""Test 3: ChatGPT import roles, main path, skips, placeholders, idempotency."""

from pathlib import Path

from cog.importers.chatgpt import import_chatgpt
from cog.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "chatgpt" / "conversations.json"


def _traces(home):
    return {t.locator: t for t in Store(home).iter_traces()}


def test_import_keeps_the_right_nodes(fresh_home):
    counts = import_chatgpt(Store(fresh_home), FIXTURE)
    assert counts["new"] == 8
    traces = _traces(fresh_home)
    assert set(traces) == {
        "n-user-old",
        "n-user-new",
        "n-asst1",
        "n-multimodal",
        "n-noct",
        "n-asst2",
        "b-user",
        "b-asst",
    }
    # hidden, system, tool, empty, code and message-less nodes are skipped
    assert counts["ignored"]["hidden"] == 1
    assert counts["ignored"]["role:tool"] == 1
    assert counts["ignored"]["role:system"] == 1
    assert counts["ignored"]["empty"] == 1
    assert counts["ignored"]["content_type:code"] == 1
    assert counts["ignored"]["no_message"] == 1


def test_roles_and_main_path(fresh_home):
    import_chatgpt(Store(fresh_home), FIXTURE)
    traces = _traces(fresh_home)
    assert traces["n-user-new"].role == "self"
    assert traces["n-asst1"].role == "ai_assistant"
    assert traces["n-user-old"].on_main_path is False
    assert traces["n-user-new"].on_main_path is True
    assert traces["n-asst2"].on_main_path is True


def test_multimodal_dict_part_becomes_placeholder(fresh_home):
    import_chatgpt(Store(fresh_home), FIXTURE)
    traces = _traces(fresh_home)
    assert "[non-text content: image_asset_pointer]" in traces["n-multimodal"].text


def test_parent_points_at_nearest_kept_ancestor(fresh_home):
    import_chatgpt(Store(fresh_home), FIXTURE)
    traces = _traces(fresh_home)
    # n-asst1's parent n-tool is skipped, so it hangs off the last kept user message.
    assert traces["n-asst1"].parent == traces["n-user-new"].id
    assert traces["n-multimodal"].parent == traces["n-asst1"].id
    assert traces["n-user-old"].parent is None


def test_timestamp_fallback(fresh_home):
    import_chatgpt(Store(fresh_home), FIXTURE)
    traces = _traces(fresh_home)
    assert traces["n-asst1"].expressed_at_precision == "exact"
    assert traces["n-asst1"].expressed_at == "2023-11-14T22:16:40Z"
    # n-noct has no create_time: falls back to conversation create_time, approx
    assert traces["n-noct"].expressed_at_precision == "approx"
    assert traces["n-noct"].expressed_at == "2023-11-14T22:13:20Z"


def test_spans_are_written(fresh_home):
    import_chatgpt(Store(fresh_home), FIXTURE)
    spans = list(Store(fresh_home).iter_spans())
    assert spans
    traces = {t.id: t for t in Store(fresh_home).iter_traces()}
    for span in spans:
        assert traces[span.trace].text[span.start : span.end] == span.text


def test_real_export_author_role_shape(fresh_home, tmp_path):
    """Real exports put the role at message.author.role, with no top-level role."""
    data = [
        {
            "conversation_id": "real-1",
            "title": "Real shape",
            "create_time": 1700000000.0,
            "current_node": "a",
            "mapping": {
                "u": {
                    "id": "u", "parent": None, "children": ["a"],
                    "message": {
                        "id": "u", "author": {"role": "user", "name": None},
                        "create_time": 1700000001.0,
                        "content": {"content_type": "text", "parts": ["Hello there"]},
                        "metadata": {},
                    },
                },
                "a": {
                    "id": "a", "parent": "u", "children": [],
                    "message": {
                        "id": "a", "author": {"role": "assistant", "name": None},
                        "create_time": 1700000002.0,
                        "content": {"content_type": "text", "parts": ["General Kenobi"]},
                    },
                },
            },
        }
    ]
    path = tmp_path / "conversations.json"
    path.write_text(__import__("json").dumps(data))
    counts = import_chatgpt(Store(fresh_home), path)
    assert counts["new"] == 2
    traces = {t.locator: t for t in Store(fresh_home).iter_traces()}
    assert traces["u"].role == "self"
    assert traces["a"].role == "ai_assistant"
    assert traces["a"].parent == traces["u"].id


def test_reimport_adds_no_traces(fresh_home):
    import_chatgpt(Store(fresh_home), FIXTURE)
    before = list(Store(fresh_home).iter_traces())
    counts = import_chatgpt(Store(fresh_home), FIXTURE)
    after = list(Store(fresh_home).iter_traces())
    assert counts["new"] == 0
    assert counts["existing"] == 8
    assert len(after) == len(before)
