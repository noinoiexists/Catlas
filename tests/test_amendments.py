"""T14-T20 from PLAN §23 (A24), plus A18's shuffled-rebuild test."""

import random
import shutil
import sqlite3
from pathlib import Path

from typer.testing import CliRunner

from cog import embed as embed_mod
from cog import ids, projection
from cog.cli import app
from cog.importers.vault import import_vault
from cog.models import Adjudication, AgentRef, Assertion, Evidence, Trace
from cog.pipeline import judged_pairs, link as link_mod, self_spans
from cog.pipeline.run import pending_consolidation, pending_traces, run_pipeline
from cog.search import search
from cog.segment import spans_for_trace
from cog.store import Store
from cog.validator import origin_key_v1

FIXTURES = Path(__file__).parent / "fixtures"


def _trace(document, locator, text, expressed_at="2024-01-01T00:00:00Z",
           precision="day", parent=None, kind="fragment", role="self"):
    return Trace(
        id=ids.trace_id("cli", document, locator, parent, text),
        kind=kind, channel="cli", document=document, locator=locator, parent=parent,
        role=role, expressed_at=expressed_at, expressed_at_precision=precision,
        recorded_at=ids.utc_now(), capture_mode="deliberate", text=text,
    )


def _append(store, traces):
    spans = []
    for trace in traces:
        spans.extend(spans_for_trace(trace))
    store.append("traces", traces)
    store.append("spans", spans)
    projection.ingest(traces + spans, store.home)
    return spans


def _vault_note(tmp_path, name, created, body):
    vault = tmp_path / f"vault-{name}"
    vault.mkdir()
    (vault / f"{name}.md").write_text(f"---\ncreated: {created}\n---\n{body}\n")
    return vault


# T14: identical expressed_at => deterministic order across runs (A13)
def test_t14_identical_timestamps_are_deterministic(fresh_home):
    store = Store(fresh_home)
    text = "The same sentence appears twice."
    first = _trace("doc:same", "one", text)
    second = _trace("doc:same", "two", text)
    _append(store, [first, second])

    def canonical_ids():
        conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
        try:
            rows = conn.execute(
                "SELECT id, trace, is_canonical FROM spans WHERE document='doc:same'"
                " ORDER BY id"
            ).fetchall()
        finally:
            conn.close()
        return rows

    rows = canonical_ids()
    canonical = [row for row in rows if row[2] == 1]
    assert len(canonical) == 1
    assert canonical[0][1] == min(first.id, second.id)  # trace id is the tiebreak

    first_pending = [t.id for t in pending_traces(store, "extract-1")]
    assert first_pending == [t.id for t in pending_traces(store, "extract-1")]
    assert first_pending == sorted(first_pending, key=lambda tid: tid)

    projection.rebuild(store)
    assert canonical_ids() == rows


# T15: identical first_seen_at in different documents are linkable (A14)
def test_t15_same_first_seen_at_is_linkable(fresh_home, tmp_path):
    store = Store(fresh_home)
    import_vault(store, _vault_note(tmp_path, "a", "2023-05-01", "Memory is a filter."))
    import_vault(store, _vault_note(tmp_path, "b", "2023-05-01", "I keep thinking about memory."))

    span_a = self_spans(fresh_home, _trace_id_for(fresh_home, "vault:a.md"))[0]
    span_b = self_spans(fresh_home, _trace_id_for(fresh_home, "vault:b.md"))[0]
    assert span_a["first_seen_at"] == span_b["first_seen_at"]

    strict = search(query=span_a["text"], before=span_a["first_seen_at"],
                    exclude_documents=["vault:a.md"])
    assert span_b["id"] not in [row["span_id"] for row in strict["results"]]

    inclusive = search(query=span_a["text"], at_or_before=span_a["first_seen_at"],
                       exclude_documents=["vault:a.md"], exclude_spans=[span_a["id"]])
    assert span_b["id"] in [row["span_id"] for row in inclusive["results"]]

    pairs = link_mod.candidate_pairs(store, [span_a], judged=set())
    assert (span_a["id"], span_b["id"]) in pairs


def _trace_id_for(home, document):
    conn = sqlite3.connect(home / "derived" / "index.sqlite")
    try:
        return conn.execute(
            "SELECT DISTINCT trace FROM spans WHERE document=? ORDER BY trace", (document,)
        ).fetchone()[0]
    finally:
        conn.close()


# T16: judged pairs dedupe (a,b) and (b,a) (A14)
def test_t16_judged_pairs_are_canonical_and_idempotent(fresh_home):
    store = Store(fresh_home)
    run_a = ids.new_id("run_")
    run_b = ids.new_id("run_")
    records = [
        RunRecordStub("item_done", "link-1", run_a, [("sp_b", "sp_a")]),
        RunRecordStub("item_done", "link-1", run_b, [("sp_a", "sp_b")]),
    ]
    projection.ingest(records, fresh_home)
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    try:
        rows = conn.execute("SELECT a, b FROM judged_pairs").fetchall()
    finally:
        conn.close()
    assert rows == [("sp_a", "sp_b")]
    assert rows[0][0] < rows[0][1]


def RunRecordStub(event, agent, run, pairs):
    from cog.models import RunRecord

    return RunRecord(
        id=ids.new_id("run_"), ts=ids.utc_now(), event=event, agent=agent, run=run,
        unit="trace:tr_test", judged_pairs=pairs,
    )


def test_t16_candidate_pairs_are_not_represented_twice(fresh_home, tmp_path):
    store = Store(fresh_home)
    import_vault(store, _vault_note(tmp_path, "a", "2023-05-01", "Memory is a filter."))
    import_vault(store, _vault_note(tmp_path, "b", "2023-04-30", "I keep thinking about memory."))
    span_a = self_spans(fresh_home, _trace_id_for(fresh_home, "vault:a.md"))[0]
    span_b = self_spans(fresh_home, _trace_id_for(fresh_home, "vault:b.md"))[0]

    first = link_mod.candidate_pairs(store, [span_a], judged=set())
    assert (span_a["id"], span_b["id"]) in first
    judged = {projection.canonical_pair(*first[0])}
    assert link_mod.candidate_pairs(store, [span_a], judged=judged) == []


# T17: re-consolidation pending set and rejected-edge suppression (A12)
def test_t17_consolidation_fingerprints_and_rejected_edges(fresh_home, fake_llm):
    store = Store(fresh_home)
    text_a = "Memory is a filter that selects."
    text_b = "Memory is a filter that survives."
    traces = [_trace("doc:a", "a", text_a), _trace("doc:b", "b", text_b)]
    spans = _append(store, traces)
    span_a, span_b = spans[0].id, spans[1].id

    now = ids.utc_now()
    user = AgentRef(kind="user")
    handles = []
    for handle_id, span_id in (("hd_a", span_a), ("hd_b", span_b)):
        handles.append(
            Assertion(id=f"as_label_{handle_id}", ts=now, by=user, level="record",
                      type="handle_label", predicate="idea", subject=[handle_id],
                      label="memory as a filter", vocab_version="1")
        )
        handles.append(
            Assertion(id=f"as_member_{handle_id}", ts=now, by=user, level="record",
                      type="handle_member", predicate="member_of", subject=[span_id],
                      object=[handle_id], vocab_version="1")
        )
    store.append("assertions", handles)
    projection.ingest(handles, fresh_home)
    embed_mod.embed_missing(store, fake_llm)

    pending = pending_consolidation(store)
    assert [item["id"] for item in pending] == ["hd_a", "hd_b"]

    fake_llm.queue(
        "consolidate-1",
        {"judgments": [{
            "candidate_handle_id": "hd_b", "relation": "same_as", "direction": None,
            "span_a": span_a, "quote_a": text_a[:20], "span_b": span_b,
            "quote_b": text_b[:20], "gloss": "same question", "confidence": 0.8,
        }]},
    )
    run_pipeline(store, only="consolidate")
    assert pending_consolidation(store) == []
    identities = [a for a in store.iter_assertions() if a.type == "handle_identity"]
    assert len(identities) == 1

    # a new member changes hd_a's fingerprint, so only hd_a is pending again
    extra = _trace("doc:c", "c", "A new memory thought.")
    extra_spans = _append(store, [extra])
    member = Assertion(
        id="as_member_hd_a2", ts=ids.utc_now(), by=user, level="record",
        type="handle_member", predicate="member_of", subject=[extra_spans[0].id],
        object=["hd_a"], vocab_version="1",
    )
    store.append("assertions", [member])
    projection.ingest([member], fresh_home)
    assert [item["id"] for item in pending_consolidation(store)] == ["hd_a"]

    # a rejected identity edge must still suppress the pair
    adjudication = Adjudication(
        id=ids.new_id("adj_"), ts=ids.utc_now(), target=identities[0].id, verdict="reject"
    )
    store.append("adjudications", [adjudication])
    projection.ingest([adjudication], fresh_home)

    calls_before = len(fake_llm.calls)
    run_pipeline(store, only="consolidate")
    assert len(fake_llm.calls) == calls_before  # no candidates => no call
    assert len([a for a in store.iter_assertions() if a.type == "handle_identity"]) == 1
    assert pending_consolidation(store) == []


# T18: origin_key_v1 stability (A19)
def test_t18_origin_key_v1(fresh_home):
    def make(**overrides):
        base = dict(
            id="as_1", ts="2024-01-01T00:00:00Z", by=AgentRef(kind="agent", agent="a"),
            level="record", type="relation", predicate="develops", subtype=None,
            subject=["sp_a", "sp_b"], object=["sp_c"], evidence=[], vocab_version="1",
        )
        base.update(overrides)
        return Assertion(**base)

    base = origin_key_v1(make())
    assert origin_key_v1(make(id="as_2")) == base  # ids do not matter
    assert origin_key_v1(make(subject=["sp_b", "sp_a"])) == base  # order does not matter
    assert origin_key_v1(make(subject=["sp_a", "sp_a", "sp_b"])) == base  # duplicates collapse
    assert origin_key_v1(make(predicate="revises")) != base
    assert origin_key_v1(make(subtype="diachronic_change")) != base
    assert origin_key_v1(make(subject=["sp_a"])) != base
    assert origin_key_v1(make(object=["sp_d"])) != base


# T19: unset embedding model is supported (A20)
def test_t19_unset_embed_model(fresh_home, tmp_path, monkeypatch):
    store = Store(fresh_home)
    import_vault(store, _vault_note(tmp_path, "a", "2023-05-01", "Memory is a filter."))
    monkeypatch.delenv("COG_EMBED_MODEL", raising=False)

    result = CliRunner().invoke(app, ["embed"])
    assert result.exit_code == 0, result.output
    assert "no embedding model configured; semantic search disabled" in result.output

    found = search(query="memory")
    assert found["scope"]["embeddings_used"] is False
    assert found["scope"]["mode_used"] == "fts"
    assert found["results"]


# T20: timeline day granularity reports precision (A13)
def test_t20_timeline_day_precision(fresh_home, tmp_path):
    store = Store(fresh_home)
    import_vault(store, _vault_note(tmp_path, "a", "2023-05-01", "Memory is a filter."))
    import_vault(store, _vault_note(tmp_path, "b", "2023-05-01", "Memory selects what survives."))

    from cog.mcp_server import timeline

    result = timeline(query="memory", granularity="day")
    assert result["periods"]
    matching = [row for row in result["periods"] if row["matching"]]
    assert matching
    for row in matching:
        assert row["period"] == "2023-05-01"
        assert row["precision"] == "day"
        assert row["low_precision"] is True
        assert row["total"] >= row["matching"]


# A23: status link metrics and the degraded-retrieval warning
def test_a23_link_metrics(fresh_home, tmp_path):
    from cog.models import RunRecord

    store = Store(fresh_home)
    import_vault(store, _vault_note(tmp_path, "a", "2023-05-01", "Memory is a filter."))
    trace_id = _trace_id_for(fresh_home, "vault:a.md")
    span = self_spans(fresh_home, trace_id)[0]
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [
            RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent="link-1", run=run_id),
            RunRecord(
                id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent="link-1",
                run=run_id, unit=f"trace:{trace_id}", trace=trace_id,
                judged_pairs=[(span["id"], "sp_other")],
            ),
        ],
    )
    projection.ingest(list(store.iter_runs()), fresh_home)
    metrics = projection.status_report(store)["link_metrics"]
    assert metrics["pairs_judged"] == 1
    assert metrics["spans"] == 1
    assert metrics["mean_candidates_per_span"] == 1.0
    assert metrics["degraded"] is True


def test_failed_llm_call_keeps_unit_pending(fresh_home):
    from cog.models import RunRecord

    store = Store(fresh_home)
    failed_trace = _trace("doc:failed", "f", "A thought that must be retried.")
    dropped_trace = _trace("doc:dropped", "d", "A thought whose proposal was invalid.")
    _append(store, [failed_trace, dropped_trace])
    span = self_spans(fresh_home, failed_trace.id)[0]

    records = [
        RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent="extract-1",
            run=ids.new_id("run_"), unit=f"trace:{failed_trace.id}", trace=failed_trace.id,
            errors=["APIStatusError: Error code: 402 - Payment Required"],
        ),
        RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent="link-1",
            run=ids.new_id("run_"), unit=f"trace:{failed_trace.id}", trace=failed_trace.id,
            judged_pairs=[(span["id"], "sp_other")],
            errors=["APIStatusError: Error code: 402 - Payment Required"],
        ),
        RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent="extract-1",
            run=ids.new_id("run_"), unit=f"trace:{dropped_trace.id}", trace=dropped_trace.id,
            errors=["V2: quote not found verbatim in sp_x"],
        ),
    ]
    projection.ingest(records, fresh_home)

    assert [t.id for t in pending_traces(store, "extract-1")] == [failed_trace.id]
    # link never ran for the dropped trace either, so both remain pending for link
    assert {t.id for t in pending_traces(store, "link-1")} == {
        failed_trace.id, dropped_trace.id,
    }
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    try:
        assert conn.execute("SELECT COUNT(*) FROM judged_pairs").fetchone()[0] == 0
        assert conn.execute(
            "SELECT COUNT(*) FROM processed WHERE unit = ?", (f"trace:{dropped_trace.id}",)
        ).fetchone()[0] == 1  # a validation drop is processed; an API failure is not
    finally:
        conn.close()


def test_llm_fails_fast_without_model(monkeypatch):
    from cog.llm import LLM, LLMError

    monkeypatch.setenv("COG_LLM_BASE_URL", "http://example.invalid/v1")
    monkeypatch.setenv("COG_LLM_API_KEY", "test-key")
    monkeypatch.delenv("COG_LLM_MODEL", raising=False)
    with __import__("pytest").raises(LLMError):
        LLM()


def test_pipeline_checkpoints_each_batch(fresh_home, fake_llm, monkeypatch):
    from cog.pipeline import run as run_mod

    monkeypatch.setattr(run_mod, "ITEM_BATCH", 2)
    store = Store(fresh_home)
    traces = [_trace(f"doc:{i}", f"loc{i}", f"A distinct thought number {i}.") for i in range(5)]
    _append(store, traces)
    for _ in range(5):
        fake_llm.queue("extract-1", {"spans": [], "uptake": []})

    summary = run_pipeline(store, only="extract")
    assert summary["extract"] == 5
    done = [
        record for record in store.iter_runs()
        if record.event == "item_done" and record.agent == "extract-1"
    ]
    assert len(done) == 5  # three batches, every item checkpointed
    assert {record.unit for record in done} == {f"trace:{trace.id}" for trace in traces}


def test_consolidation_is_skipped_without_embed_model(fresh_home, fake_llm, monkeypatch):
    store = Store(fresh_home)
    text = "A thought worth keeping."
    spans = _append(store, [_trace("doc:x", "x", text)])
    now = ids.utc_now()
    user = AgentRef(kind="user")
    assertions = [
        Assertion(id="as_label_x", ts=now, by=user, level="record", type="handle_label",
                  predicate="idea", subject=["hd_x"], label="a thought", vocab_version="1"),
        Assertion(id="as_member_x", ts=now, by=user, level="record", type="handle_member",
                  predicate="member_of", subject=[spans[0].id], object=["hd_x"],
                  vocab_version="1"),
    ]
    store.append("assertions", assertions)
    projection.ingest(assertions, fresh_home)
    monkeypatch.delenv("COG_EMBED_MODEL", raising=False)

    calls = len(fake_llm.calls)
    run_pipeline(store, only="consolidate")
    assert len(fake_llm.calls) == calls
    assert [item["id"] for item in pending_consolidation(store)] == ["hd_x"]


# A18: shuffled assertion files rebuild to identical table dumps
def test_a18_shuffled_assertion_files_rebuild_identically(fresh_home, tmp_path):
    store = Store(fresh_home)
    import_vault(store, _vault_note(tmp_path, "a", "2023-05-01", "Memory is a filter."))
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    span_id = conn.execute("SELECT id FROM spans ORDER BY id LIMIT 1").fetchone()[0]
    conn.close()

    now = ids.utc_now()
    extra = []
    for index in range(6):
        extra.append(
            Assertion(
                id=f"as_shuffle_{index}", ts=now, by=AgentRef(kind="user"), level="record",
                type="unit", predicate="idea", subject=[span_id],
                evidence=[Evidence(span=span_id, quote="Memory is a filter")],
                vocab_version="1",
            )
        )
    store.append("assertions", extra)
    projection.ingest(extra, fresh_home)
    store.commit("seed")

    projection.rebuild(store)
    baseline = dump(fresh_home)

    for path in sorted((fresh_home / "log" / "assertions").glob("*.jsonl")):
        lines = path.read_text().splitlines()
        random.Random(0).shuffle(lines)
        path.write_text("\n".join(lines) + "\n")

    projection.rebuild(store)
    first = dump(fresh_home)
    projection.rebuild(store)
    second = dump(fresh_home)
    assert first == second
    assert first == baseline


def dump(home):
    conn = sqlite3.connect(Path(home) / "derived" / "index.sqlite")
    tables = [
        row[0]
        for row in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'"
            " AND name NOT LIKE 'sqlite_%' AND name NOT LIKE 'spans_fts_%' ORDER BY name"
        )
    ]
    out = {}
    for name in tables:
        columns = [row[1] for row in conn.execute(f'PRAGMA table_info("{name}")')]
        order = ", ".join(f'"{column}"' for column in columns)
        out[name] = conn.execute(f'SELECT * FROM "{name}" ORDER BY {order}').fetchall()
    conn.close()
    return out
