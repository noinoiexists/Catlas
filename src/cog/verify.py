"""Integrity tools: `cog verify` and `cog cite-check` (PLAN §17)."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

from . import ids, validator
from .models import Adjudication, Assertion, RunRecord, Span, Trace
from .segment import segment, spans_for_trace
from .store import Store

_CITATION = re.compile(r"\[(sp_[0-9a-f]+)\]")
_QUOTED_CITATION = re.compile(r'"([^"]*)"\s*\[(sp_[0-9a-f]+)\]')


def _load(path: Path, model, errors: list[str]) -> list:
    if not path.exists():
        return []
    records = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if not line.strip():
            continue
        try:
            records.append(model.model_validate_json(line))
        except Exception as exc:  # noqa: BLE001 - report and continue
            errors.append(f"{path.name}:{number}: {exc}")
    return records


def _git_deletions(store: Store, errors: list[str]) -> None:
    result = subprocess.run(
        ["git", "diff", "HEAD", "--numstat", "--", "traces.jsonl", "spans.jsonl", "log"],
        cwd=store.home,
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        errors.append(f"cannot inspect git history: {result.stderr.strip()}")
        return
    for line in result.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        _added, deleted, path = parts
        if deleted.isdigit() and int(deleted) > 0:
            errors.append(f"{path}: {deleted} committed line(s) deleted in the working tree")


def verify(store: Store) -> dict:
    errors: list[str] = []
    traces = _load(store.home / "traces.jsonl", Trace, errors)
    spans = _load(store.home / "spans.jsonl", Span, errors)
    assertions: list[Assertion] = []
    for path in sorted((store.home / "log" / "assertions").glob("*.jsonl")):
        assertions += _load(path, Assertion, errors)
    adjudications: list[Adjudication] = []
    for path in sorted((store.home / "log" / "adjudications").glob("*.jsonl")):
        adjudications += _load(path, Adjudication, errors)
    runs = _load(store.home / "log" / "runs.jsonl", RunRecord, errors)

    seen: dict[str, str] = {}
    for record in traces + spans + assertions + adjudications + runs:
        if record.id in seen:
            errors.append(f"duplicate id {record.id}")
        seen[record.id] = type(record).__name__

    trace_by_id = {trace.id: trace for trace in traces}
    span_by_id = {span.id: span for span in spans}
    assertion_ids = {assertion.id for assertion in assertions}
    handle_ids: set[str] = set()
    for assertion in assertions:
        for ref in assertion.subject + assertion.object:
            if ref.startswith("hd_"):
                handle_ids.add(ref)

    for span in spans:
        trace = trace_by_id.get(span.trace)
        if trace is None:
            errors.append(f"span {span.id}: dangling trace {span.trace}")
            continue
        if trace.text[span.start : span.end] != span.text:
            errors.append(f"span {span.id}: text != trace.text[start:end]")

    def known(ref: str) -> bool:
        return ref in span_by_id or ref in assertion_ids or ref in handle_ids

    for assertion in assertions:
        for ref in assertion.subject + assertion.object:
            if not known(ref):
                errors.append(f"assertion {assertion.id}: dangling ref {ref}")
        for evidence in assertion.evidence:
            if evidence.span not in span_by_id:
                errors.append(f"assertion {assertion.id}: dangling evidence span {evidence.span}")
        if assertion.supersedes and assertion.supersedes not in assertion_ids:
            errors.append(f"assertion {assertion.id}: dangling supersedes {assertion.supersedes}")
        if assertion.by.kind == "agent":
            if not assertion.evidence:
                errors.append(f"assertion {assertion.id}: agent assertion has no evidence")
            for evidence in assertion.evidence:
                span = span_by_id.get(evidence.span)
                if span is None:
                    continue
                quote, source = ids.normalize(evidence.quote), ids.normalize(span.text)
                if len(quote) < min(8, len(source)) or quote not in source:
                    errors.append(
                        f"assertion {assertion.id}: V2 quote not found in {evidence.span}"
                    )

    for adjudication in adjudications:
        if adjudication.target not in assertion_ids:
            errors.append(f"adjudication {adjudication.id}: dangling target {adjudication.target}")
        if adjudication.replacement and adjudication.replacement not in assertion_ids:
            errors.append(
                f"adjudication {adjudication.id}: dangling replacement {adjudication.replacement}"
            )
    for run in runs:
        if run.trace and run.trace not in trace_by_id:
            errors.append(f"run {run.id}: dangling trace {run.trace}")

    # A9: re-segment only traces whose stored spans are seg1.
    spans_by_trace: dict[str, list[Span]] = {}
    for span in spans:
        spans_by_trace.setdefault(span.trace, []).append(span)
    resegmented = 0
    for trace_id, stored in spans_by_trace.items():
        if any(span.segmenter != "seg1" for span in stored):
            continue
        trace = trace_by_id.get(trace_id)
        if trace is None:
            continue
        resegmented += 1
        stored = sorted(stored, key=lambda span: span.seq)
        expected = spans_for_trace(trace)
        actual = [(span.seq, span.start, span.end, span.author, span.id) for span in stored]
        wanted = [(span.seq, span.start, span.end, span.author, span.id) for span in expected]
        if actual != wanted:
            errors.append(f"trace {trace_id}: seg1 does not reproduce stored spans")

    _git_deletions(store, errors)

    return {
        "ok": not errors,
        "errors": errors,
        "counts": {
            "traces": len(traces),
            "spans": len(spans),
            "assertions": len(assertions),
            "adjudications": len(adjudications),
            "runs": len(runs),
            "resegmented_traces": resegmented,
        },
    }


def cite_check(text: str, store: Store) -> dict:
    spans = {span.id: span for span in store.iter_spans()}
    missing: list[str] = []
    bad_quotes: list[dict] = []
    verified = 0
    for match in _CITATION.finditer(text):
        span_id = match.group(1)
        if span_id not in spans and span_id not in missing:
            missing.append(span_id)
    for match in _QUOTED_CITATION.finditer(text):
        quote, span_id = match.group(1), match.group(2)
        span = spans.get(span_id)
        if span is None:
            continue
        verified += 1
        if ids.normalize(quote) not in ids.normalize(span.text):
            bad_quotes.append({"span": span_id, "quote": quote})
    return {
        "ok": not missing and not bad_quotes,
        "missing_spans": sorted(missing),
        "bad_quotes": bad_quotes,
        "verified_quotes": verified,
    }
