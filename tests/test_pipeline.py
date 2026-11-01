"""Test 11: pipeline with FakeLLM — dropped hallucinations, handles, processed,
judged pairs, consolidate proposes but never merges."""

import sqlite3

from cog import ids, projection
from cog.importers.vault import import_vault
from cog.models import AgentRef, Assertion
from cog.pipeline import judged_pairs, link as link_mod, self_spans
from cog.pipeline.run import run_pipeline
from cog.store import Store


def _make_vault(tmp_path):
    vault = tmp_path / "vault"
    vault.mkdir()
    (vault / "a.md").write_text(
        "---\ncreated: 2023-06-01\n---\nMemory is a filter.\n\nMemory selects what survives.\n"
    )
    (vault / "b.md").write_text(
        "---\ncreated: 2023-01-01\n---\nI have been thinking about memory for years.\n"
    )
    return vault


def _span(home, document):
    conn = sqlite3.connect(home / "derived" / "index.sqlite")
    row = conn.execute(
        "SELECT id, text FROM spans WHERE document = ? AND is_canonical = 1"
        " AND author = 'self' ORDER BY seq LIMIT 1",
        (document,),
    ).fetchone()
    conn.close()
    return row


def _setup(fresh_home, tmp_path):
    import_vault(Store(fresh_home), _make_vault(tmp_path))
    store = Store(fresh_home)
    span_a = _span(fresh_home, "vault:a.md")
    span_b = _span(fresh_home, "vault:b.md")

    now = ids.utc_now()
    existing = [
        Assertion(
            id="as_existing_label", ts=now, by=AgentRef(kind="user"), level="record",
            type="handle_label", predicate="idea", subject=["hd_existing"],
            label="memory as a filter", vocab_version="1",
        ),
        Assertion(
            id="as_existing_member", ts=now, by=AgentRef(kind="user"), level="record",
            type="handle_member", predicate="member_of", subject=[span_b[0]],
            object=["hd_existing"], vocab_version="1",
        ),
    ]
    store.append("assertions", existing)
    projection.ingest(existing, fresh_home)
    return store, span_a, span_b


def _queue(fake_llm, span_a, span_b):
    # extract runs oldest-first: b.md (no annotations) then a.md
    fake_llm.queue("extract-1", {"spans": [], "uptake": []})
    fake_llm.queue(
        "extract-1",
        {
            "spans": [
                {
                    "span_id": span_a[0],
                    "unit_types": ["idea"],
                    "unmapped_label": None,
                    "external_text": False,
                    "external_quote": None,
                    "handles": [
                        {
                            "handle_id": None,
                            "new_label": "memory as a filter",
                            "new_kind": "idea",
                            "quote": "Memory is a filter.",
                            "confidence": 0.9,
                        },
                        {
                            "handle_id": None,
                            "new_label": "false memory",
                            "new_kind": "idea",
                            "quote": "This quote is not in the span.",
                            "confidence": 0.3,
                        },
                    ],
                }
            ],
            "uptake": [],
        },
    )
    fake_llm.queue(
        "link-1",
        {
            "relations": [
                {
                    "new_span_id": span_a[0],
                    "earlier_span_id": span_b[0],
                    "relation": "develops",
                    "subtype": None,
                    "grade": "inferred",
                    "quote_new": "Memory is a filter.",
                    "quote_earlier": "thinking about memory",
                    "gloss": "elaborates an earlier interest in memory",
                    "confidence": 0.7,
                }
            ]
        },
    )
    fake_llm.queue(
        "consolidate-1",
        {
            "judgments": [
                {
                    "candidate_handle_id": "hd_existing",
                    "relation": "same_as",
                    "direction": None,
                    "span_a": span_a[0],
                    "quote_a": "Memory is a filter.",
                    "span_b": span_b[0],
                    "quote_b": "thinking about memory",
                    "gloss": "the same question in different words",
                    "confidence": 0.8,
                }
            ]
        },
    )


def test_pipeline_end_to_end(fresh_home, tmp_path, fake_llm):
    store, span_a, span_b = _setup(fresh_home, tmp_path)
    _queue(fake_llm, span_a, span_b)

    summary = run_pipeline(store)
    assert summary["extract"] == 2  # b.md and a.md
    assert summary["link"] == 2

    assertions = list(store.iter_assertions())
    by_type = {}
    for assertion in assertions:
        by_type.setdefault(assertion.type, []).append(assertion)

    assert [a.predicate for a in by_type["unit"]] == ["idea"]
    agent_labels = [a for a in by_type["handle_label"] if a.by.kind == "agent"]
    assert len(agent_labels) == 1  # the hallucinated label was dropped
    assert agent_labels[0].label == "memory as a filter"
    assert not any(a.label == "false memory" for a in assertions)
    assert len([a for a in by_type["handle_member"] if a.by.kind == "agent"]) == 1
    assert by_type["relation"][0].predicate == "develops"
    assert len(by_type["handle_identity"]) == 1

    # the hallucinated quote was logged
    extract_errors = [
        error
        for record in store.iter_runs()
        if record.event == "item_done" and record.agent == "extract-1"
        for error in record.errors
    ]
    assert any(error.startswith("V2") for error in extract_errors)

    # consolidate proposes only: no merge, no adjudication
    assert list(store.iter_adjudications()) == []
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    identity_status = conn.execute(
        "SELECT s.status FROM assertions a JOIN assertion_status s ON s.id = a.id"
        " WHERE a.type = 'handle_identity'"
    ).fetchall()
    labels = conn.execute(
        "SELECT r.ref FROM assertions a JOIN assertion_refs r ON r.assertion = a.id"
        " WHERE a.type = 'handle_label' AND r.role = 'subject' ORDER BY r.ref"
    ).fetchall()
    conn.close()
    assert identity_status == [("proposed",)]
    assert len(labels) == 2
    assert {row[0] for row in labels} == {"hd_existing", agent_labels[0].subject[0]}


def test_second_run_makes_no_calls(fresh_home, tmp_path, fake_llm):
    store, span_a, span_b = _setup(fresh_home, tmp_path)
    _queue(fake_llm, span_a, span_b)
    run_pipeline(store)
    calls = len(fake_llm.calls)
    assert calls == 4  # two extract (b, a), one link, one consolidate

    summary = run_pipeline(store)
    assert len(fake_llm.calls) == calls
    assert summary["calls"] == 0


def test_judged_pairs_are_not_represented(fresh_home, tmp_path, fake_llm):
    store, span_a, span_b = _setup(fresh_home, tmp_path)
    _queue(fake_llm, span_a, span_b)
    run_pipeline(store)

    judged = judged_pairs(fresh_home)
    assert projection.canonical_pair(span_a[0], span_b[0]) in judged

    trace_id = sqlite3.connect(fresh_home / "derived" / "index.sqlite").execute(
        "SELECT trace FROM spans WHERE id = ?", (span_a[0],)
    ).fetchone()[0]
    group = self_spans(fresh_home, trace_id)
    assert group
    assert link_mod.candidate_pairs(store, group, judged) == []
