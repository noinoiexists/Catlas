"""Pipeline orchestration and run records (PLAN §13)."""

from __future__ import annotations

import math
import random
from concurrent.futures import ThreadPoolExecutor

from .. import config as config_mod
from .. import embed as embed_mod
from .. import ids, projection, validator
from ..llm import get_llm
from ..models import AgentRef, RunRecord
from ..store import Store
from . import consolidate as consolidate_mod
from . import extract as extract_mod
from . import handle_rows, judged_pairs, link as link_mod, member_spans, prompts, self_spans, trace_spans

EXTRACT = "extract-1"
LINK = "link-1"
CONSOLIDATE = "consolidate-1"


def _chrono(trace):
    return (trace.expressed_at is None, trace.expressed_at or "", trace.id)


def _merge_usage(total: dict, usage: dict) -> None:
    for key, value in usage.items():
        if isinstance(value, (int, float)):
            total[key] = total.get(key, 0) + value


def pending_traces(store: Store, agent: str) -> list:
    conn = projection.connect(store.home)
    try:
        rows = conn.execute(
            "SELECT DISTINCT s.trace FROM spans s WHERE s.is_canonical = 1 AND s.author = 'self'"
            " AND NOT EXISTS (SELECT 1 FROM processed p WHERE p.agent = ? AND p.trace = s.trace)",
            (agent,),
        ).fetchall()
    finally:
        conn.close()
    wanted = {row[0] for row in rows}
    return sorted((t for t in store.iter_traces() if t.id in wanted), key=_chrono)


def _select(traces: list, limit: int | None, sample: int | None) -> list:
    ordered = sorted(traces, key=_chrono)
    if sample is not None:
        # DECISION: --sample uses a fixed seed so a calibration run is reproducible.
        chosen = random.Random(0).sample(ordered, min(sample, len(ordered)))
        return sorted(chosen, key=_chrono)
    if limit is not None:
        return ordered[:limit]
    return ordered


def plan(store: Store, only: str | None = None, limit: int | None = None, sample: int | None = None) -> dict:
    extract_pending = pending_traces(store, EXTRACT) if only in (None, "extract") else []
    link_pending = pending_traces(store, LINK) if only in (None, "link") else []
    union = {t.id: t for t in extract_pending + link_pending}
    selected = _select(list(union.values()), limit, sample)
    extract_ids = {t.id for t in extract_pending}
    link_ids = {t.id for t in link_pending}
    extract_items = [t for t in selected if t.id in extract_ids]
    link_items = [t for t in selected if t.id in link_ids]

    link_calls = 0
    for trace in link_items:  # DECISION: estimate counts one call per group of <=3 spans.
        count = len(self_spans(store.home, trace.id))
        link_calls += math.ceil(count / 3) if count else 0
    consolidate_calls = len(extract_items) if only in (None, "consolidate") else 0
    return {
        "extract_items": extract_items,
        "link_items": link_items,
        "extract_calls": len(extract_items),
        "link_calls": link_calls,
        "consolidate_calls": consolidate_calls,
        "total_calls": len(extract_items) + link_calls + consolidate_calls,
    }


def _parallel(functions: list) -> list:
    def safe(fn):
        try:
            return fn(), None
        except Exception as exc:  # noqa: BLE001 - recorded per item, never fatal
            return None, f"{type(exc).__name__}: {exc}"

    workers = max(1, config_mod.load().llm_concurrency)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = [pool.submit(safe, fn) for fn in functions]
        return [future.result() for future in futures]


def _accept(ctx, assertions, errors) -> list:
    accepted = []
    for item in assertions:
        violations, lint = validator.validate(item, ctx)
        if violations:
            errors.extend(violations)
            continue
        item.lint = lint
        accepted.append(item)
        ctx.assertions[item.id] = item
        ctx.statuses[item.id] = "proposed"
        if item.type == "handle_label":
            for ref in item.subject:
                if ref.startswith("hd_"):
                    ctx.handle_ids.add(ref)
    return accepted


def _write_item(store: Store, assertions: list, record: RunRecord) -> list:
    store.append_many([("assertions", assertions), ("runs", [record])])
    projection.ingest(assertions + [record], store.home)
    return assertions


def _extract_phase(store, items, llm, vocab, version, model) -> dict:
    system = prompts.extract_system(vocab)
    prompt_sha = store.save_prompt(system)
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent=EXTRACT,
                   model=model, prompt_sha=prompt_sha)],
    )
    by = AgentRef(kind="agent", agent=EXTRACT, model=model, prompt_sha=prompt_sha, run=run_id)
    traces_by_id = {trace.id: trace for trace in store.iter_traces()}

    jobs = []
    for trace in items:
        spans = self_spans(store.home, trace.id)
        span_map = {span["id"]: span["text"] for span in spans}
        ai_span_ids: set[str] = set()
        preceding = None
        parent = traces_by_id.get(trace.parent) if trace.parent else None
        if parent is not None and parent.role == "ai_assistant":
            ai_spans = trace_spans(store.home, parent.id)
            ai_span_ids = {span["id"] for span in ai_spans}
            preceding = "\n".join(f"[{s['id']}] {s['text']}" for s in ai_spans)[:2000]
        handles = extract_mod.select_handles(store.home, list(span_map))
        jobs.append(
            {
                "trace": trace,
                "span_map": span_map,
                "ai_span_ids": ai_span_ids,
                "user": extract_mod.build_user_message(trace, spans, preceding, handles),
            }
        )

    outcomes = _parallel(
        [
            lambda job=job: llm.chat_json(
                system, job["user"], extract_mod.ExtractResult, agent=EXTRACT
            )
            for job in jobs
        ]
    )

    totals: dict = {}
    assertions_total = 0
    new_handles: list[dict] = []
    for job, (outcome, error) in zip(jobs, outcomes):
        errors: list[str] = []
        assertions = []
        usage: dict = {}
        if error:
            errors.append(error)
        else:
            obj, usage = outcome
            assertions = extract_mod.extract_assertions(
                obj, job["span_map"], job["ai_span_ids"], by, version, errors
            )
        ctx = validator.context_from_store(store)
        accepted = _accept(ctx, assertions, errors)
        record = RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent=EXTRACT,
            model=model, prompt_sha=prompt_sha, trace=job["trace"].id,
            errors=errors, usage=dict(usage),
        )
        _write_item(store, accepted, record)
        for item in accepted:
            if item.type == "handle_label":
                new_handles.append(
                    {"id": item.subject[0], "label": item.label, "kind": item.predicate}
                )
        _merge_usage(totals, usage)
        assertions_total += len(accepted)

    store.append(
        "runs",
        [RunRecord(id=ids.new_id("run_"), ts=ids.utc_now(), event="run_end", agent=EXTRACT,
                   model=model, prompt_sha=prompt_sha, usage=totals)],
    )
    deduped = {handle["id"]: handle for handle in new_handles}
    return {
        "items": len(jobs),
        "assertions": assertions_total,
        "calls": int(totals.get("calls", 0)),
        "new_handles": list(deduped.values()),
    }


def _link_phase(store, items, llm, vocab, version, model) -> dict:
    system = prompts.link_system(vocab)
    prompt_sha = store.save_prompt(system)
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent=LINK,
                   model=model, prompt_sha=prompt_sha)],
    )
    by = AgentRef(kind="agent", agent=LINK, model=model, prompt_sha=prompt_sha, run=run_id)

    judged = judged_pairs(store.home)
    jobs = []
    flat_calls = []
    for trace in items:
        spans = self_spans(store.home, trace.id)
        groups = [spans[i : i + 3] for i in range(0, len(spans), 3)]
        trace_pairs: list[tuple[str, str]] = []
        calls = []
        for group in groups:
            pairs = link_mod.candidate_pairs(store, group, judged)
            judged.update(pairs)
            trace_pairs.extend(pairs)
            if pairs:
                meta = link_mod.segment_meta(store, pairs)
                calls.append(
                    {
                        "pairs": pairs,
                        "user": link_mod.build_user_message(group, pairs, meta),
                    }
                )
        jobs.append({"trace": trace, "pairs": trace_pairs, "calls": calls})
        flat_calls.extend(calls)

    outcomes = _parallel(
        [
            lambda call=call: llm.chat_json(
                system, call["user"], link_mod.LinkResult, agent=LINK
            )
            for call in flat_calls
        ]
    )
    by_call = {}
    for index, call in enumerate(flat_calls):
        by_call[id(call)] = outcomes[index]

    totals: dict = {}
    assertions_total = 0
    for job in jobs:
        errors: list[str] = []
        assertions = []
        usage: dict = {}
        for call in job["calls"]:
            outcome, error = by_call[id(call)]
            if error:
                errors.append(error)
                continue
            obj, call_usage = outcome
            _merge_usage(usage, call_usage)
            assertions.extend(
                link_mod.link_assertions(obj, call["pairs"], by, version, errors)
            )
        ctx = validator.context_from_store(store)
        accepted = _accept(ctx, assertions, errors)
        record = RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent=LINK,
            model=model, prompt_sha=prompt_sha, trace=job["trace"].id,
            judged_pairs=job["pairs"], errors=errors, usage=usage,
        )
        _write_item(store, accepted, record)
        _merge_usage(totals, usage)
        assertions_total += len(accepted)

    store.append(
        "runs",
        [RunRecord(id=ids.new_id("run_"), ts=ids.utc_now(), event="run_end", agent=LINK,
                   model=model, prompt_sha=prompt_sha, usage=totals)],
    )
    return {
        "items": len(jobs),
        "assertions": assertions_total,
        "calls": int(totals.get("calls", 0)),
    }


def _consolidate_phase(store, new_handles, llm, vocab, version, model) -> dict:
    if not new_handles:
        return {"calls": 0, "assertions": 0}
    # New handle labels need vectors before similarity can be computed.
    embed_mod.embed_missing(store, llm)
    existing = handle_rows(store.home)
    jobs = []
    for handle in new_handles:
        candidates = consolidate_mod.find_candidates(store.home, handle["id"], existing)
        if not candidates:
            continue
        handle_members = member_spans(store.home, handle["id"])
        candidate_members = {
            candidate["handle"]: member_spans(store.home, candidate["handle"])
            for candidate in candidates
        }
        jobs.append(
            {
                "handle": handle,
                "candidates": candidates,
                "user": consolidate_mod.build_user_message(
                    handle, handle_members, candidates, candidate_members
                ),
            }
        )
    if not jobs:
        return {"calls": 0, "assertions": 0}

    system = prompts.consolidate_system(vocab)
    prompt_sha = store.save_prompt(system)
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent=CONSOLIDATE,
                   model=model, prompt_sha=prompt_sha)],
    )
    by = AgentRef(
        kind="agent", agent=CONSOLIDATE, model=model, prompt_sha=prompt_sha, run=run_id
    )
    outcomes = _parallel(
        [
            lambda job=job: llm.chat_json(
                system, job["user"], consolidate_mod.ConsolidateResult, agent=CONSOLIDATE
            )
            for job in jobs
        ]
    )
    totals: dict = {}
    assertions_total = 0
    for job, (outcome, error) in zip(jobs, outcomes):
        errors: list[str] = []
        assertions = []
        usage: dict = {}
        if error:
            errors.append(error)
        else:
            obj, usage = outcome
            assertions = consolidate_mod.consolidate_assertions(
                obj, job["handle"], job["candidates"], by, version, errors
            )
        ctx = validator.context_from_store(store)
        accepted = _accept(ctx, assertions, errors)
        record = RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent=CONSOLIDATE,
            model=model, prompt_sha=prompt_sha, errors=errors, usage=usage,
        )
        _write_item(store, accepted, record)
        _merge_usage(totals, usage)
        assertions_total += len(accepted)

    store.append(
        "runs",
        [RunRecord(id=ids.new_id("run_"), ts=ids.utc_now(), event="run_end", agent=CONSOLIDATE,
                   model=model, prompt_sha=prompt_sha, usage=totals)],
    )
    return {"calls": int(totals.get("calls", 0)), "assertions": assertions_total}


def run_pipeline(
    store: Store,
    only: str | None = None,
    limit: int | None = None,
    sample: int | None = None,
    llm=None,
) -> dict:
    llm = llm or get_llm()
    cfg = config_mod.load()
    embed_mod.embed_missing(store, llm)  # step 0
    vocab = validator.load_vocab(store.home)
    version = str(vocab.get("version", "1"))
    planned = plan(store, only, limit, sample)

    summary = {"extract": 0, "link": 0, "consolidate": 0, "calls": 0, "assertions": 0}
    new_handles: list[dict] = []
    if only in (None, "extract") and planned["extract_items"]:
        result = _extract_phase(
            store, planned["extract_items"], llm, vocab, version, cfg.llm_model
        )
        summary["extract"] = result["items"]
        summary["calls"] += result["calls"]
        summary["assertions"] += result["assertions"]
        new_handles = result["new_handles"]
    if only in (None, "link") and planned["link_items"]:
        result = _link_phase(store, planned["link_items"], llm, vocab, version, cfg.llm_model)
        summary["link"] = result["items"]
        summary["calls"] += result["calls"]
        summary["assertions"] += result["assertions"]
    if only in (None, "consolidate"):
        result = _consolidate_phase(
            store, new_handles, llm, vocab, version, cfg.llm_model
        )
        summary["consolidate"] = result["calls"]
        summary["calls"] += result["calls"]
        summary["assertions"] += result["assertions"]
    return summary
