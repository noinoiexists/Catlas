"""Test 8 (+ V1 and A2's V10): validator rules."""

import pytest
import yaml
from pydantic import ValidationError

from cog import ids
from cog.models import AgentRef, Assertion, CounterEvidence, Evidence, Scope, Span
from cog.store import package_vocab
from cog.validator import ValidatorContext, origin_key_v1, validate

VOCAB = yaml.safe_load(package_vocab())

SELF_TEXT = "I keep returning to the idea that memory is a filter."
AI_TEXT = "Memory is a filter that selects what survives."
THIRD_TEXT = "A filter discards most of what passes through it."


def _span(sid, text, author="self"):
    return Span(
        id=sid,
        trace="tr_1",
        document="d",
        seq=0,
        start=0,
        end=len(text),
        text=text,
        author=author,
        text_sha=ids.sha(ids.normalize(text)),
    )


SPANS = {
    "sp_self": _span("sp_self", SELF_TEXT),
    "sp_ai": _span("sp_ai", AI_TEXT, author="ai_assistant"),
    "sp_third": _span("sp_third", THIRD_TEXT),
}


def ctx(assertions=(), statuses=None, handle_ids=()):
    return ValidatorContext(
        spans=dict(SPANS),
        assertions={a.id: a for a in assertions},
        statuses=statuses or {},
        handle_ids=set(handle_ids),
        vocab=VOCAB,
    )


def assertion(**overrides):
    base = dict(
        id="as_1",
        ts="2024-01-01T00:00:00Z",
        by=AgentRef(kind="agent", agent="extract-1"),
        level="record",
        type="unit",
        predicate="idea",
        subject=["sp_self"],
        evidence=[Evidence(span="sp_self", quote="memory is a filter")],
        vocab_version="1",
    )
    base.update(overrides)
    return Assertion(**base)


def test_valid_assertion_passes():
    assert validate(assertion(), ctx()) == ([], [])


def test_fake_quote_rejected():
    bad = assertion(evidence=[Evidence(span="sp_self", quote="memory is a sieve")])
    violations, _ = validate(bad, ctx())
    assert any(v.startswith("V2") for v in violations)


def test_unknown_predicate_rejected():
    violations, _ = validate(assertion(predicate="banana"), ctx())
    assert any(v.startswith("V4") for v in violations)


def test_unmapped_predicate_accepted():
    violations, _ = validate(assertion(predicate="unmapped:memory-as-filter"), ctx())
    assert violations == []


def test_agent_supersedes_rejected():
    violations, _ = validate(assertion(supersedes="as_other"), ctx())
    assert any(v.startswith("V8") for v in violations)


def test_unit_on_ai_span_rejected():
    bad = assertion(
        subject=["sp_ai"],
        evidence=[Evidence(span="sp_ai", quote="memory is a filter")],
    )
    violations, _ = validate(bad, ctx())
    assert any(v.startswith("V6") for v in violations)


def test_hypothesis_without_counter_evidence_rejected():
    hyp = assertion(
        type="hypothesis",
        predicate="pattern",
        scope=Scope(time_range=("2024-01-01", "2024-12-31"), channels=["vault"]),
        evidence=[
            Evidence(span="sp_self", quote="memory is a filter"),
            Evidence(span="sp_third", quote="A filter discards most"),
            Evidence(span="sp_ai", quote="selects what survives"),
        ],
    )
    violations, _ = validate(hyp, ctx())
    assert any(v.startswith("V7") for v in violations)


def test_in_tension_with_without_subtype_rejected():
    rel = assertion(
        type="relation",
        predicate="in_tension_with",
        subject=["sp_self"],
        object=["sp_third"],
        evidence=[
            Evidence(span="sp_self", quote="memory is a filter"),
            Evidence(span="sp_third", quote="A filter discards most"),
        ],
    )
    violations, _ = validate(rel, ctx())
    assert any(v.startswith("V4") for v in violations)


def test_identity_phrasing_lints_but_is_accepted():
    violations, lint = validate(assertion(gloss="You are a systematizer at heart."), ctx())
    assert violations == []
    assert lint and lint[0].startswith("L1")


def test_v1_rejects_unknown_level():
    with pytest.raises(ValidationError):
        assertion(level="mind")
    hacked = assertion().model_copy(update={"level": "mind"})
    violations, _ = validate(hacked, ctx())
    assert any(v.startswith("V1") for v in violations)


def test_v10_blocks_duplicates_unless_rejected():
    existing = assertion(id="as_old")
    violations, _ = validate(assertion(id="as_new"), ctx([existing], {"as_old": "proposed"}))
    assert "duplicate" in violations

    violations, _ = validate(assertion(id="as_new"), ctx([existing], {"as_old": "rejected"}))
    assert "duplicate" not in violations


def test_v10_ignores_agent_name():
    a = assertion(id="as_a", by=AgentRef(kind="agent", agent="link-1"))
    b = assertion(id="as_b", by=AgentRef(kind="agent", agent="extract-1"))
    assert origin_key_v1(a) == origin_key_v1(b)


def test_new_handle_label_may_use_a_new_handle_id():
    label = assertion(
        type="handle_label",
        predicate="idea",
        subject=["hd_new"],
        label="memory as a filter",
        evidence=[Evidence(span="sp_self", quote="memory is a filter")],
    )
    violations, _ = validate(label, ctx())
    assert violations == []


def test_user_supersedes_must_exist():
    user = assertion(
        id="as_user",
        by=AgentRef(kind="user"),
        supersedes="as_missing",
        evidence=[],
    )
    violations, _ = validate(user, ctx())
    assert any(v.startswith("V8") for v in violations)
