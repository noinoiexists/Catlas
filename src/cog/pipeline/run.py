"""Pipeline orchestration and run records (PLAN §13, amended by A10-A18)."""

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

# DECISION: phases are processed in bounded batches. Each item's assertions and
# item_done are written as soon as its batch completes, so a full run shows progress,
# bounds memory, and a crash loses at most one batch instead of the whole phase.
ITEM_BATCH = 32


def _chrono(trace):
    """A13: one ordering key, with precision rank breaking timestamp ties."""
    return (
        trace.expressed_at or "",
        projection.PRECISION_RANK.get(trace.expressed_at_precision, 4),
        trace.id,
    )


def _merge_usage(total: dict, usage: dict) -> None:
    for key, value in usage.items():
        if key == "response_format":
            total[key] = total.get(key, True) and bool(value)
        elif isinstance(value, (int, float)):
            total[key] = total.get(key, 0) + value


def pending_traces(store: Store, agent: str) -> list:
    conn = projection.connect(store.home)
    try:
        rows = conn.execute(
            "SELECT DISTINCT s.trace FROM spans s WHERE s.is_canonical = 1 AND s.author = 'self'"
            " AND NOT EXISTS (SELECT 1 FROM processed p"
            "                 WHERE p.agent = ? AND p.unit = 'trace:' || s.trace)",
            (agent,),
        ).fetchall()
    finally:
        conn.close()
    wanted = {row[0] for row in rows}
    return sorted((t for t in store.iter_traces() if t.id in wanted), key=_chrono)


def pending_consolidation(store: Store) -> list[dict]:
    conn = projection.connect(store.home)
    try:
        return projection.pending_handles(conn)
    finally:
        conn.close()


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
    # Without an embedding model there are no label-vector candidates. Skipping keeps
    # handles pending instead of marking them consolidated with nothing proposed.
    consolidation = (
        pending_consolidation(store)
        if only in (None, "consolidate") and config_mod.load().embed_model
        else []
    )

    # DECISION: estimate one call per group of <=3 spans, from a single grouped query
    # (never open one connection per trace: that made a 9k-trace plan scan take minutes).
    span_counts: dict[str, int] = {}
    if link_items:
        conn = projection.connect(store.home)
        try:
            span_counts = {
                row[0]: row[1]
                for row in conn.execute(
                    "SELECT trace, COUNT(*) FROM spans"
                    " WHERE is_canonical = 1 AND author = 'self' GROUP BY trace"
                )
            }
        finally:
            conn.close()
    link_calls = sum(math.ceil(span_counts.get(trace.id, 0) / 3) for trace in link_items)
    return {
        "extract_items": extract_items,
        "link_items": link_items,
        "pending_handles": consolidation,
        "extract_calls": len(extract_items),
        "link_calls": link_calls,
        "consolidate_calls": len(consolidation),
        "total_calls": len(extract_items) + link_calls + len(consolidation),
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
    # A18: within one item, append proposals in origin_key_v1 order.
    ordered = sorted(assertions, key=validator.origin_key_v1)
    store.append_many([("assertions", ordered), ("runs", [record])])
    projection.ingest(ordered + [record], store.home)
    return ordered


def _extract_phase(store, items, llm, vocab, version, model) -> dict:
    system = prompts.extract_system(vocab)
    prompt_sha = store.save_prompt(system)
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent=EXTRACT, run=run_id,
                   model=model, prompt_sha=prompt_sha)],
    )
    by = AgentRef(kind="agent", agent=EXTRACT, model=model, prompt_sha=prompt_sha, run=run_id)
    traces_by_id = {trace.id: trace for trace in store.iter_traces()}

    totals: dict = {}
    assertions_total = 0
    items_done = 0
    for start in range(0, len(items), ITEM_BATCH):
        batch = items[start : start + ITEM_BATCH]
        jobs = []
        for trace in batch:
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

        for job, (outcome, error) in zip(jobs, outcomes):
            errors: list[str] = []
            assertions = []
            usage: dict = {}
            if error:
                errors.append(error)
                usage = {"failed": True}
            else:
                obj, usage = outcome
                assertions = extract_mod.extract_assertions(
                    obj, job["span_map"], job["ai_span_ids"], by, version, errors
                )
            ctx = validator.context_from_store(store)
            accepted = _accept(ctx, assertions, errors)
            record = RunRecord(
                id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent=EXTRACT,
                run=run_id, unit=f"trace:{job['trace'].id}", trace=job["trace"].id,
                model=model, prompt_sha=prompt_sha, errors=errors, usage=dict(usage),
            )
            _write_item(store, accepted, record)
            _merge_usage(totals, usage)
            assertions_total += len(accepted)
            items_done += 1

    store.append(
        "runs",
        [RunRecord(id=ids.new_id("run_"), ts=ids.utc_now(), event="run_end", agent=EXTRACT,
                   run=run_id, model=model, prompt_sha=prompt_sha, usage=totals)],
    )
    return {"items": items_done, "assertions": assertions_total,
            "calls": int(totals.get("calls", 0))}


def _link_phase(store, items, llm, vocab, version, model) -> dict:
    system = prompts.link_system(vocab)
    prompt_sha = store.save_prompt(system)
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent=LINK, run=run_id,
                   model=model, prompt_sha=prompt_sha)],
    )
    by = AgentRef(kind="agent", agent=LINK, model=model, prompt_sha=prompt_sha, run=run_id)

    judged = judged_pairs(store.home)
    totals: dict = {}
    assertions_total = 0
    items_done = 0
    for start in range(0, len(items), ITEM_BATCH):
        batch = items[start : start + ITEM_BATCH]
        jobs = []
        flat_calls = []
        for trace in batch:
            spans = self_spans(store.home, trace.id)
            groups = [spans[i : i + 3] for i in range(0, len(spans), 3)]
            trace_pairs: list[tuple[str, str]] = []
            calls = []
            for group in groups:
                pairs = link_mod.candidate_pairs(store, group, judged)
                for pair in pairs:
                    judged.add(projection.canonical_pair(*pair))
                trace_pairs.extend(pairs)
                if pairs:
                    meta = link_mod.segment_meta(store, pairs)
                    calls.append(
                        {"pairs": pairs, "user": link_mod.build_user_message(group, pairs, meta)}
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

        for job in jobs:
            errors: list[str] = []
            assertions = []
            usage: dict = {}
            for call in job["calls"]:
                outcome, error = by_call[id(call)]
                if error:
                    errors.append(error)
                    usage["failed"] = True
                    continue
                obj, call_usage = outcome
                _merge_usage(usage, call_usage)
                assertions.extend(
                    link_mod.link_assertions(obj, call["pairs"], by, version, errors)
                )
            ctx = validator.context_from_store(store)
            accepted = _accept(ctx, assertions, errors)
            pair_records = sorted({projection.canonical_pair(*pair) for pair in job["pairs"]})
            record = RunRecord(
                id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent=LINK,
                run=run_id, unit=f"trace:{job['trace'].id}", trace=job["trace"].id,
                model=model, prompt_sha=prompt_sha, judged_pairs=pair_records,
                errors=errors, usage=usage,
            )
            _write_item(store, accepted, record)
            _merge_usage(totals, usage)
            assertions_total += len(accepted)
            items_done += 1

    store.append(
        "runs",
        [RunRecord(id=ids.new_id("run_"), ts=ids.utc_now(), event="run_end", agent=LINK,
                   run=run_id, model=model, prompt_sha=prompt_sha, usage=totals)],
    )
    return {"items": items_done, "assertions": assertions_total,
            "calls": int(totals.get("calls", 0))}


def _consolidate_phase(store, llm, vocab, version, model) -> dict:
    # Handle labels minted by extract need vectors before candidate similarity (A12).
    embed_mod.embed_missing(store, llm)
    pending = pending_consolidation(store)
    if not pending:
        return {"items": 0, "calls": 0, "assertions": 0}
    system = prompts.consolidate_system(vocab)
    prompt_sha = store.save_prompt(system)
    run_id = ids.new_id("run_")
    store.append(
        "runs",
        [RunRecord(id=run_id, ts=ids.utc_now(), event="run_start", agent=CONSOLIDATE,
                   run=run_id, model=model, prompt_sha=prompt_sha)],
    )
    by = AgentRef(
        kind="agent", agent=CONSOLIDATE, model=model, prompt_sha=prompt_sha, run=run_id
    )
    existing = handle_rows(store.home)
    totals: dict = {}
    assertions_total = 0
    calls = 0

    for handle in pending:
        # Recomputed just in time: earlier calls may have added identity edges.
        candidates = consolidate_mod.find_candidates(store.home, handle["id"], existing)
        errors: list[str] = []
        assertions = []
        usage: dict = {}
        if candidates:
            handle_members = member_spans(store.home, handle["id"])
            candidate_members = {
                candidate["handle"]: member_spans(store.home, candidate["handle"])
                for candidate in candidates
            }
            user = consolidate_mod.build_user_message(
                handle, handle_members, candidates, candidate_members
            )
            try:
                # DECISION: consolidation calls run sequentially so each candidate set
                # sees the identity edges proposed earlier in this run (A12).
                obj, usage = llm.chat_json(
                    system, user, consolidate_mod.ConsolidateResult, agent=CONSOLIDATE
                )
                calls += int(usage.get("calls", 0))
                assertions = consolidate_mod.consolidate_assertions(
                    obj, handle, candidates, by, version, errors
                )
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{type(exc).__name__}: {exc}")
                usage["failed"] = True
            _merge_usage(totals, usage)
        ctx = validator.context_from_store(store)
        accepted = _accept(ctx, assertions, errors)
        record = RunRecord(
            id=ids.new_id("run_"), ts=ids.utc_now(), event="item_done", agent=CONSOLIDATE,
            run=run_id, unit=f"handle:{handle['id']}", model=model,
            prompt_sha=prompt_sha, errors=errors,
            usage={**usage, "fingerprint": handle["fingerprint"]},
        )
        _write_item(store, accepted, record)
        assertions_total += len(accepted)

    store.append(
        "runs",
        [RunRecord(id=ids.new_id("run_"), ts=ids.utc_now(), event="run_end", agent=CONSOLIDATE,
                   run=run_id, model=model, prompt_sha=prompt_sha, usage=totals)],
    )
    return {"items": len(pending), "calls": calls, "assertions": assertions_total}


def run_pipeline(
    store: Store,
    only: str | None = None,
    limit: int | None = None,
    sample: int | None = None,
    planned: dict | None = None,
    llm=None,
) -> dict:
    llm = llm or get_llm()
    cfg = config_mod.load()
    embed_mod.embed_missing(store, llm)  # step 0; no-op in FTS-only mode (A20)
    vocab = validator.load_vocab(store.home)
    version = str(vocab.get("version", "1"))
    planned = planned or plan(store, only, limit, sample)
    if not cfg.llm_model and (
        planned["extract_items"] or planned["link_items"] or planned["pending_handles"]
    ):
        raise RuntimeError("COG_LLM_MODEL is not set; refusing to send model=None")

    summary = {"extract": 0, "link": 0, "consolidate": 0, "calls": 0, "assertions": 0}
    if only in (None, "extract") and planned["extract_items"]:
        result = _extract_phase(
            store, planned["extract_items"], llm, vocab, version, cfg.llm_model
        )
        summary["extract"] = result["items"]
        summary["calls"] += result["calls"]
        summary["assertions"] += result["assertions"]
    if only in (None, "link") and planned["link_items"]:
        result = _link_phase(store, planned["link_items"], llm, vocab, version, cfg.llm_model)
        summary["link"] = result["items"]
        summary["calls"] += result["calls"]
        summary["assertions"] += result["assertions"]
    if only in (None, "consolidate") and cfg.embed_model:
        result = _consolidate_phase(store, llm, vocab, version, cfg.llm_model)
        summary["consolidate"] = result["calls"]
        summary["calls"] += result["calls"]
        summary["assertions"] += result["assertions"]
    return summary
