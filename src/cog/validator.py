"""Assertion validator (PLAN §12, plus A2's V10 dedupe)."""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

import yaml

from . import ids
from .models import Adjudication, Assertion, Span
from .store import Store, package_vocab

_VOCAB_KEY = {
    "unit": "unit_types",
    "relation": "relations",
    "handle_label": "handle_kinds",
    "handle_member": "handle_member",
    "handle_identity": "handle_identity",
    "authorship": "authorship",
    "challenge": "challenge",
    "hypothesis": "hypothesis",
}

_UNMAPPED = re.compile(r"unmapped:.{1,40}", re.S)

_LINT_PATTERNS = [
    re.compile(r"\byou (are|were) (a|an|the|someone)\b", re.I),
    re.compile(r"\byour (personality|true self|identity|psyche|unconscious|subconscious)\b", re.I),
    re.compile(
        r"\byou (really |truly |secretly |deeply |unconsciously |subconsciously )?"
        r"(believe|want|think|feel|fear|desire|intend)\b",
        re.I,
    ),
    re.compile(r"\b(deep down|at heart|fundamentally you)\b", re.I),
    re.compile(r"\bthe (user|person) (is|believes|wants|feels|thinks)\b", re.I),
]

_SELF_ONLY_TYPES = {"unit", "handle_member", "challenge", "authorship"}


@dataclass
class ValidatorContext:
    spans: dict[str, Span]
    assertions: dict[str, Assertion]
    statuses: dict[str, str]
    handle_ids: set[str]
    vocab: dict

    def exists(self, ref: str) -> bool:
        return ref in self.spans or ref in self.assertions or ref in self.handle_ids


def load_vocab(home: Path) -> dict:
    path = Path(home) / "vocab.yaml"
    if path.exists():
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return yaml.safe_load(package_vocab()) or {}


def origin_key_v1(a: Assertion) -> str:
    """A19: exact v1 idempotency key. Derived; safe to recompute on rebuild."""
    payload = (
        "v1\n"
        + a.type
        + "\n"
        + a.predicate
        + "\n"
        + (a.subtype or "")
        + "\n"
        + ",".join(sorted(set(a.subject)))
        + "\n"
        + ",".join(sorted(set(a.object)))
    )
    return ids.sha(payload)


def compute_statuses(
    assertions: list[Assertion], adjudications: list[Adjudication]
) -> dict[str, str]:
    superseded = {a.supersedes for a in assertions if a.supersedes}
    latest: dict[str, Adjudication] = {}
    for adj in adjudications:
        current = latest.get(adj.target)
        if current is None or adj.ts >= current.ts:  # later adjudication wins
            latest[adj.target] = adj
    verdicts = {
        "endorse": "endorsed",
        "reject": "rejected",
        "refine": "refined",
        "unsure": "unsure",
    }
    statuses: dict[str, str] = {}
    for a in assertions:
        if a.id in superseded:
            statuses[a.id] = "superseded"
        elif a.id in latest:
            statuses[a.id] = verdicts[latest[a.id].verdict]
        else:
            statuses[a.id] = "proposed"
    return statuses


def context_from_store(store: Store) -> ValidatorContext:
    spans = {s.id: s for s in store.iter_spans()}
    assertions = {a.id: a for a in store.iter_assertions()}
    statuses = compute_statuses(list(assertions.values()), list(store.iter_adjudications()))
    handle_ids: set[str] = set()
    for a in assertions.values():
        for ref in a.subject + a.object:
            if ref.startswith("hd_"):
                handle_ids.add(ref)
    return ValidatorContext(spans, assertions, statuses, handle_ids, load_vocab(store.home))


def _lint(a: Assertion) -> list[str]:
    fields = {"gloss": a.gloss, "label": a.label}
    if a.counter_evidence:
        fields["counter_evidence.summary"] = a.counter_evidence.summary
    lint = []
    for field, value in fields.items():
        if not value:
            continue
        if any(pattern.search(value) for pattern in _LINT_PATTERNS):
            lint.append(f"L1: identity phrasing in {field}")
    return lint


def validate(a: Assertion, ctx: ValidatorContext) -> tuple[list[str], list[str]]:
    violations: list[str] = []

    # V1
    if a.level not in ("record", "world"):
        violations.append("V1: level must be record or world")

    # V2
    if a.by.kind == "agent":
        if not a.evidence:
            violations.append("V2: agent assertions need evidence")
        for item in a.evidence:
            span = ctx.spans.get(item.span)
            if span is None:
                continue  # V3 reports the missing span
            quote, source = ids.normalize(item.quote), ids.normalize(span.text)
            minimum = min(8, len(source))
            if len(quote) < minimum or quote not in source:
                violations.append(f"V2: quote not found verbatim in {item.span}")

    # V3
    for ref in a.subject:
        if a.type == "handle_label" and ref.startswith("hd_"):
            continue
        if not ctx.exists(ref):
            violations.append(f"V3: unknown id {ref}")
    for ref in a.object:
        if not ctx.exists(ref):
            violations.append(f"V3: unknown id {ref}")
    for item in a.evidence:
        if not ctx.exists(item.span):
            violations.append(f"V3: unknown id {item.span}")

    # V4
    allowed = ctx.vocab.get(_VOCAB_KEY[a.type], [])
    unmapped = a.type in ("unit", "relation") and _UNMAPPED.fullmatch(a.predicate)
    if a.predicate not in allowed and not unmapped:
        violations.append(f"V4: predicate {a.predicate!r} not in vocab for {a.type}")
    if a.predicate == "in_tension_with":
        if a.subtype not in ctx.vocab.get("tension_subtypes", []):
            violations.append("V4: in_tension_with requires a tension subtype")

    # V5
    if a.type == "relation":
        if len(a.subject) != 1 or len(a.object) != 1:
            violations.append("V5: relation needs one subject span and one object span")
        if not all(ref in ctx.spans for ref in a.subject + a.object):
            violations.append("V5: relation subject and object must be spans")
        if a.by.kind == "agent" and a.subject and a.object:
            quoted = {item.span for item in a.evidence}
            if a.subject[0] not in quoted or a.object[0] not in quoted:
                violations.append("V5: agent relation needs a quote from each span")

    # V6
    if a.type in _SELF_ONLY_TYPES:
        for ref in a.subject:
            span = ctx.spans.get(ref)
            if span is not None and span.author != "self":
                violations.append(f"V6: {a.type} subject {ref} is not self-authored")

    # V7
    if a.type == "hypothesis":
        if a.scope is None:
            violations.append("V7: hypothesis needs a scope")
        if len({item.span for item in a.evidence}) < 3:
            violations.append("V7: hypothesis needs >=3 distinct evidence spans")
        if a.counter_evidence is None or not a.counter_evidence.queries:
            violations.append("V7: hypothesis needs counter-evidence with >=1 query")

    # V8
    if a.by.kind == "agent" and a.supersedes:
        violations.append("V8: agents cannot supersede assertions")
    if a.by.kind == "user" and a.supersedes and a.supersedes not in ctx.assertions:
        violations.append("V8: user supersedes must point at an existing assertion")

    # V9
    if a.confidence is not None and not (0.0 <= a.confidence <= 1.0):
        violations.append("V9: confidence must be in [0,1]")
    if a.gloss is not None and len(a.gloss) > 400:
        violations.append("V9: gloss exceeds 400 chars")
    if a.type == "handle_label" and (a.label is None or not (3 <= len(a.label) <= 80)):
        violations.append("V9: handle_label needs a label of 3-80 chars")

    # V10 (A2)
    if a.by.kind == "agent":
        key = origin_key_v1(a)
        for other in ctx.assertions.values():
            if (
                origin_key_v1(other) == key
                and ctx.statuses.get(other.id, "proposed") != "rejected"
            ):
                violations.append("duplicate")
                break

    return violations, _lint(a)
