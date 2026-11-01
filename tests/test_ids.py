"""Test 1: ids are deterministic; the trace id changes when the parent changes."""

from cog import ids


def test_sha_and_normalize_are_deterministic():
    assert ids.sha("abc") == ids.sha("abc")
    assert ids.normalize("  HÉLLO “world” —\n fine ") == 'héllo "world" - fine'


def test_trace_id_is_deterministic():
    a = ids.trace_id("chatgpt", "chatgpt:1", "node-1", None, "hello")
    b = ids.trace_id("chatgpt", "chatgpt:1", "node-1", None, "hello")
    assert a == b
    assert a.startswith("tr_") and len(a) == 3 + 20


def test_trace_id_changes_when_parent_changes():
    base = ids.trace_id("vault", "vault:a.md", "a.md", None, "same text")
    revised = ids.trace_id("vault", "vault:a.md", "a.md", "tr_parent", "same text")
    assert base != revised


def test_trace_id_changes_when_text_or_locator_changes():
    base = ids.trace_id("vault", "vault:a.md", "a.md", None, "same text")
    assert base != ids.trace_id("vault", "vault:a.md", "a.md", None, "other text")
    assert base != ids.trace_id("vault", "vault:a.md", "b.md", None, "same text")


def test_span_id_is_deterministic_and_offset_sensitive():
    a = ids.span_id("tr_x", 0, 10)
    assert a == ids.span_id("tr_x", 0, 10)
    assert a != ids.span_id("tr_x", 0, 11)
    assert a.startswith("sp_") and len(a) == 3 + 16


def test_new_id_prefix_and_uniqueness():
    a = ids.new_id("as_")
    b = ids.new_id("as_")
    assert a.startswith("as_") and b.startswith("as_")
    assert a != b


def test_blob_sha_and_utc_now_shape():
    assert ids.blob_sha(b"x") == ids.blob_sha(b"x")
    assert ids.utc_now().endswith("Z")
