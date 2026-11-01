"""Review CLI (PLAN §14). Adjudications are append-only; status stays computed."""

from __future__ import annotations

from . import ids, projection, validator
from .models import Adjudication, AgentRef, Assertion
from .store import Store

WEIGHTS = {
    "handle_identity": 5,
    "hypothesis": 4,
    "handle_label": 3,
    "challenge": 3,
    "relation": 2,
    "authorship": 2,
    "handle_member": 1,
}

BOLD = "\033[1m"
RESET = "\033[0m"

TYPE_FILTERS = ("all", "relation", "tension", "handle", "identity", "authorship", "hypothesis", "challenge")


def _weight(assertion: Assertion) -> int:
    if assertion.predicate == "in_tension_with":
        return 4
    return WEIGHTS.get(assertion.type, 0)


def _matches(assertion: Assertion, type_filter: str) -> bool:
    if type_filter == "all":
        return True
    if type_filter == "relation":
        return assertion.type == "relation" and assertion.predicate != "in_tension_with"
    if type_filter == "tension":
        return assertion.predicate == "in_tension_with"
    if type_filter == "handle":
        return assertion.type in ("handle_label", "handle_member")
    return assertion.type == type_filter


def queue(store: Store, n: int = 20, type_filter: str = "all") -> list[Assertion]:
    assertions = list(store.iter_assertions())
    statuses = validator.compute_statuses(assertions, list(store.iter_adjudications()))
    candidates = [
        assertion
        for assertion in assertions
        if statuses.get(assertion.id) == "proposed"
        and assertion.type != "unit"
        and _matches(assertion, type_filter)
    ]
    candidates.sort(
        key=lambda a: (
            -_weight(a),
            abs((a.confidence if a.confidence is not None else 0.0) - 0.6),  # DECISION
            a.ts,
            a.id,
        )
    )
    return candidates[:n]


def _span_index(store: Store):
    spans = {span.id: span for span in store.iter_spans()}
    traces = {trace.id: trace for trace in store.iter_traces()}
    return spans, traces


def _bold_quote(text: str, quote: str | None) -> str:
    if quote and quote in text:
        return text.replace(quote, f"{BOLD}{quote}{RESET}")
    if quote:
        return f"{text}\n  quote: {BOLD}{quote}{RESET}"
    return text


def render(assertion: Assertion, spans: dict, traces: dict) -> str:
    confidence = f"{assertion.confidence:.2f}" if assertion.confidence is not None else "n/a"
    header = (
        f"\n[{assertion.type}] {assertion.predicate}"
        + (f" / {assertion.subtype}" if assertion.subtype else "")
        + f"  confidence={confidence}  by={assertion.by.agent or assertion.by.kind}"
        + f"  lint={'none' if not assertion.lint else ', '.join(assertion.lint)}"
    )
    lines = [header]

    quotes = {item.span: item.quote for item in assertion.evidence}
    seen: list[str] = []
    for ref in list(assertion.subject) + list(assertion.object) + [e.span for e in assertion.evidence]:
        if ref in seen:
            continue
        seen.append(ref)
        span = spans.get(ref)
        if span is None:
            lines.append(f"  {ref} (missing)")
            continue
        trace = traces.get(span.trace)
        date = (trace.expressed_at if trace else None) or "undated"
        channel = trace.channel if trace else "?"
        title = (trace.document_title if trace else None) or (trace.document if trace else "")
        body = _bold_quote(span.text[:500], quotes.get(ref))
        lines.append(f"  -- {ref}  {date}  {channel}  {title}")
        lines.append(f"     {body}")

    if assertion.type == "handle_label" and assertion.label:
        lines.append(f"  label: {assertion.label}")
    if assertion.gloss:
        lines.append(f"  gloss: {assertion.gloss}")
    lines.append("  (e)ndorse  (r)eject  re(f)ine  (u)nsure  (s)kip  (q)uit")
    return "\n".join(lines)


def apply_verdict(
    store: Store,
    assertion: Assertion,
    verdict: str,
    note: str | None = None,
    predicate: str | None = None,
    subtype: str | None = None,
) -> tuple[Adjudication, Assertion | None]:
    replacement = None
    if verdict == "refine" and predicate:
        replacement = assertion.model_copy(
            update={
                "id": ids.new_id("as_"),
                "ts": ids.utc_now(),
                "by": AgentRef(kind="user"),
                "predicate": predicate,
                "subtype": subtype,
                "supersedes": assertion.id,
                "grade": "explicit",
                "lint": [],
            }
        )
        ctx = validator.context_from_store(store)
        violations, lint = validator.validate(replacement, ctx)
        if violations:
            # DECISION: an invalid refinement is not written; the adjudication still records
            # the decision (without a replacement).
            replacement = None
        else:
            replacement.lint = lint
            store.append("assertions", [replacement])
            projection.ingest([replacement], store.home)

    adjudication = Adjudication(
        id=ids.new_id("adj_"),
        ts=ids.utc_now(),
        target=assertion.id,
        verdict=verdict,
        note=note,
        replacement=replacement.id if replacement else None,
    )
    store.append("adjudications", [adjudication])
    projection.ingest([adjudication], store.home)
    return adjudication, replacement


def run_review(store: Store, n: int = 20, type_filter: str = "all", ask=input, say=print) -> str:
    items = queue(store, n, type_filter)
    if not items:
        say("Nothing to review.")
        store.commit("cog review: nothing")
        return "nothing"
    spans, traces = _span_index(store)
    for assertion in items:
        say(render(assertion, spans, traces))
        choice = ask("> ").strip().lower()
        if choice == "q":
            break
        if choice == "s" or choice == "":
            continue
        if choice == "e":
            apply_verdict(store, assertion, "endorse")
        elif choice == "r":
            apply_verdict(store, assertion, "reject")
        elif choice == "u":
            apply_verdict(store, assertion, "unsure")
        elif choice == "f":
            note = ask("note (optional) > ").strip() or None
            raw = ask("new predicate/subtype (Enter to keep) > ").strip()
            predicate = subtype = None
            if raw:
                # DECISION: refine input is "predicate" or "predicate:subtype".
                predicate, _, subtype = raw.partition(":")
                predicate = predicate or None
                subtype = subtype or None
            adjudication, replacement = apply_verdict(
                store, assertion, "refine", note, predicate, subtype
            )
            if predicate and replacement is None:
                say("refinement failed validation; recorded without a replacement")
        else:
            say("unknown choice; skipping")
    store.commit("cog review")
    return "ok"
