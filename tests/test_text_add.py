"""§8.5: plain-text import and CLI fragments."""

from cog.importers.text import add_fragment, import_text
from cog.store import Store


def test_import_text(fresh_home, tmp_path):
    path = tmp_path / "doc.txt"
    path.write_text("hello\nworld\n")
    counts = import_text(
        Store(fresh_home),
        path,
        channel="journal",
        title="A title",
        date="2024-02-03",
        author="self",
        refers_to="2024",
    )
    assert counts["new"] == 1
    trace = list(Store(fresh_home).iter_traces())[0]
    assert trace.kind == "document"
    assert trace.channel == "journal"
    assert trace.document.startswith("import:")
    assert trace.document == f"import:{trace.source_blob}"
    assert trace.expressed_at == "2024-02-03T00:00:00Z"
    assert trace.expressed_at_precision == "day"
    assert trace.refers_to_time == "2024"
    assert trace.document_title == "A title"
    assert trace.locator == ""
    assert (fresh_home / "blobs" / trace.source_blob[:2] / f"{trace.source_blob}.txt").exists()
    assert list(Store(fresh_home).iter_spans())


def test_import_text_without_date_is_unknown(fresh_home, tmp_path):
    path = tmp_path / "doc.txt"
    path.write_text("undated thoughts")
    import_text(Store(fresh_home), path, channel="journal")
    trace = list(Store(fresh_home).iter_traces())[0]
    assert trace.expressed_at is None
    assert trace.expressed_at_precision == "unknown"
    assert trace.role == "self"


def test_add_fragment(fresh_home):
    counts = add_fragment(Store(fresh_home), "a thought")
    assert counts["new"] == 1
    trace = list(Store(fresh_home).iter_traces())[0]
    assert trace.kind == "fragment"
    assert trace.channel == "cli"
    assert trace.document == f"cli:{trace.id}"
    assert trace.expressed_at_precision == "exact"
    assert trace.capture_mode == "deliberate"
    spans = list(Store(fresh_home).iter_spans())
    assert [s.text for s in spans] == ["a thought"]


def test_add_self_report_and_idempotency(fresh_home):
    store = Store(fresh_home)
    add_fragment(store, "dated statement", self_report=True, refers_to="last year")
    trace = list(store.iter_traces())[0]
    assert trace.kind == "self_report"
    assert trace.refers_to_time == "last year"
    counts = add_fragment(store, "dated statement", self_report=True)
    assert counts["new"] == 0
    assert len(list(store.iter_traces())) == 1
