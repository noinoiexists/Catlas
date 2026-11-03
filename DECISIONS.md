# Decisions

Judgement calls where PLAN.md was ambiguous (`# DECISION:` in code), one line each.

1. Default `vocab.yaml` ships as package data `src/cog/vocab.yaml`; `cog init` copies it verbatim.
2. `cog init` is idempotent: it creates only missing files/dirs and leaves existing ones untouched.
3. Config is read from the environment at call time (`config.load()`), not import time, so tests can repoint `COG_HOME`.
4. `Store.commit` detects "nothing changed" with `git diff --cached --quiet` after `git add -A`.
5. `Store.append` takes kind strings `traces|spans|assertions|adjudications|runs`; assertions and adjudications are routed to `log/<kind>/YYYY-MM.jsonl` by each record's `ts`.
6. `cog init` creates empty `traces.jsonl`, `spans.jsonl` and `log/runs.jsonl` so the layout of §4.2 exists on disk; readers also tolerate missing files.
7. ChatGPT/Claude export zips: the first `conversations.json` member by sorted path is used; exports without one are an error.
8. ChatGPT `content.parts` are joined with `\n` (spec says "join" without a separator).
9. Unmapped ChatGPT roles and Claude senders become trace `role="unknown"` (logged, not dropped); system/tool/hidden/content-type/empty are skipped and counted by reason.
10. If a message and its conversation both lack a timestamp, `expressed_at=None` with precision `unknown` (Claude only, since ChatGPT falls back to conversation `create_time`).
11. Claude messages with empty text are skipped and counted; a `parent_message_uuid` that names no kept message falls back to the previous kept message.
12. Vault frontmatter `created:`/`date:` is emitted as `YYYY-MM-DDT00:00:00Z` with precision `day`; an unparseable value falls back to mtime/approx/backfill.
13. `cog import text` uses `locator=""` (neither a message id nor a vault relpath) and `document_title` from `--title` only.
14. `seg1` leaves a >1800-char block whole if it contains no `". "`, `"? "`, `"! "` or newline boundary.
15. `projection.ingest(records, home=None)` takes an optional home (defaults to `$COG_HOME`) so writers index into their own store; all writers pass `store.home`.
16. Canonical-span ordering is `expressed_at` (undated last), `seq`, trace id, span id — the extra tiebreaks make `canonical_id` deterministic when timestamps tie.
17. Edge derivation is scoped: `next_in_trace`/`revision_of` per affected trace, `reply` only for `kind='chat_message'` children (notes use `revision_of`), `links_to` only for affected `vault:` documents.
18. `cog status` groups `item_done.errors` by the text before the first `:` (codes are written as `V2: ...`, `duplicate`, etc.).
19. `cog status` counts `unembedded` canonical spans against `derived/embeddings.sqlite`; if that cache does not exist, every canonical span counts as unembedded.
20. `LLM.chat_json` takes an optional `agent` routing label; the real client ignores it and it exists so FakeLLM can pick the right canned queue.
21. JSON responses are cleaned by stripping one leading/trailing ``` fence, then taking the first `{` to the last `}`.
22. A server counts as rejecting `response_format` only on HTTP 400/404/422 whose message mentions `response_format` or `json_object`; it is remembered for the client's lifetime, logged once to stderr, and recorded as `usage.response_format=false` (A20).
23. `emb.text_sha` stores the span's `text_sha` for spans and `sha(normalize(label))` for handles; a changed hash triggers re-embedding.
24. FakeLLM embeddings: sha256(text) seeds `numpy.random.default_rng`, giving 64 normal draws normalized to unit length.
25. Search query tokenisation uses a small built-in English stopword set, drops tokens shorter than 3 chars, dedupes and caps at 16 tokens.
26. Result scores: FTS uses `1/(60+rank)`, semantic uses cosine, hybrid sums the two RRF weights, random uses 0.0.
27. `n_assertions` counts distinct assertions citing the span in any reference role; `handles` lists active `handle_member` labels from the `handle_labels` view.
28. Undated spans share the bucket `undated` for the per-quarter diversity cap.
29. `channels_in_range` is computed over the base-filtered row set (all filters applied).
30. `random` mode samples `limit` spans with `random.Random(seed)` and then applies diversification.
31. `validate(a, ctx)` takes a `ValidatorContext` dataclass (spans, assertions, statuses, handle_ids, vocab); `context_from_store` builds one from the canonical files.
32. `origin_key` uses Python's `str(sorted(subject))` / `str(sorted(object))` in the A2 formula.
33. V10 treats an assertion with no computed status as `proposed`; only `rejected` lets an identical agent assertion through.
34. V9's label length rule applies only to `handle_label`; other types may carry a label unchecked.
35. Lint messages are stored as `L1: identity phrasing in <field>`.
36. `Store.append_many` exists so one item's assertions and its `item_done` are appended under a single lock.
37. Pipeline phases are batched per agent (all extracts, then all links, then consolidations) rather than interleaved per trace; link reads only spans and judged pairs, so the result is the same.
38. Every RunRecord carries `run` (its `run_start` id) and every `item_done` carries `unit`; `processed` is keyed by `(agent, unit)` and `by.run` uses the same run id (A10/A11).
39. Consolidate `item_done` records use `unit=handle:<id>` and `trace=None`; status reports pending-consolidation handles for consolidate and unprocessed trace units for extract/link (A12).
40. `--sample` uses `random.Random(0)`, so calibration sampling is reproducible.
41. The planned call count is an upper bound: extract items + one call per ≤3-span link group + the current pending-consolidation handle count (A12).
42. Pipeline assertions are `level="record"`; unit evidence is code-filled with the span's first 120 chars, and authorship falls back to that same quote when `external_quote` is missing.
43. Consolidate drops a `narrower_than` judgment that has no direction instead of guessing one.
44. A link item with no candidate pairs still gets an `item_done` (zero calls) and is marked processed.
45. Pipeline response DTOs ignore unknown JSON fields rather than failing the whole response.
46. The review queue sorts a missing confidence as 0.0.
47. `cog review --type handle` means handle_label + handle_member; `relation` excludes `in_tension_with`, and `tension` is exactly `in_tension_with`.
48. Refine input is `predicate` or `predicate:subtype`; a replacement that fails validation is not written, but the `refine` adjudication is still recorded (without a replacement).
49. `run_review` takes injectable `ask`/`say` callables (defaulting to `input`/`print`) so the manual fixture check can be scripted.
50. `mcp` is pinned `>=1.2,<2` (A22) and the server uses `mcp.server.fastmcp.FastMCP` over stdio.
51. Tool bodies are plain functions (`search`, `context`, …); MCP wrappers are named `*_tool` and registered under the spec's tool names.
52. `propose` accepts a top-level `model` key and moves it into `by.model`; it is not an `Assertion` field.
53. Handle status is the latest non-rejected label's status; all labels rejected → `rejected`, no labels → `unlabeled` (A7).
54. `context` includes a scope block; its endorsed handle group is built only from endorsed `same_as` edges.
55. `document` orders traces by the A13 key (undated first) and notes by walking parent links from each head.
56. `timeline`'s denominator is canonical self spans with `in_current=1` and `on_main_path=1`; with no query or handle, matching equals total.
57. `coverage` reports unprocessed trace units for extract-1 and link-1 plus the pending-consolidation handle count (A11/A12).
58. `assertions` returns the stored assertion JSON plus its computed status, ordered `ts DESC, id ASC`.
59. `cog views` skips entirely when `COG_VAULT` is unset; otherwise it deletes and recreates `_generated/`.
60. Handle-page filenames are `slug(label)-<last 6 chars of handle id>.md`, with the slug lowercased, dash-separated and capped at 40 chars.
61. Vault note members link as `[[relpath-without-.md]]`; non-vault traces show their document id.
62. Views use the same handle-status rule as the MCP tool (A7): latest non-rejected label, or `rejected` if all are rejected.
63. Export filenames are the document id with unsafe characters replaced; a name collision gets an 8-char hash of the document id appended.
64. Chat exports order traces by the A13 key (undated first) and use the trace role for the turn header; note exports write the head revision's text.
65. `verify` skips seg1 re-segmentation for traces with no stored spans (A9 gives no segmenter evidence for them).
66. `verify` fails if `git diff HEAD` cannot run in `$COG_HOME` (missing repo or missing HEAD).
67. `cite-check` exits non-zero when a citation span is missing or a quoted citation does not match.
68. `cog sync` runs vault import (when set), embed, the same confirmed process plan, then views (when `COG_VAULT` is set).
69. Export strips a trailing `.md` from the sanitized document id so `vault:a.md` becomes `vault-a.md`, not `vault-a.md.md`.
70. `projection.connect` refuses a pre-A11 index with a clear "run `cog rebuild`" error instead of migrating in place.
71. Canonical `(min_id, max_id)` pairs are stored both in `judged_pairs` and in each link `item_done.judged_pairs` (A14).
72. Consolidate LLM calls run sequentially so each candidate set sees identity edges proposed earlier in the run; extract and link still use `COG_LLM_CONCURRENCY` (default 4, A21). Tests pin it to 1 only because FakeLLM queues are order-sensitive.
73. A consolidate `item_done` is written even when a handle has no candidates or its call fails, which records the fingerprint as consolidated (failed calls are therefore not retried automatically).
74. The consolidation fingerprint is stored in the `item_done.usage.fingerprint` field so `cog rebuild` reproduces the exact `consolidated` row even if members changed later.
75. `COALESCE(expressed_at,'')` puts undated traces first under A13, superseding §13.1's "undated last".
76. `timeline` bucket precision is the coarsest precision among contributing traces, and `low_precision` is true for anything other than `exact`.
77. The status CONFIG block prints `urlparse(base_url).netloc` (host:port) or "unset"; the API key is never printed.
78. `propose` mints every distinct `hd_new` / `hd_new:<slug>` sentinel in a `handle_label` subject and always returns `minted_handles`.
79. `meta.repeat_of` points at the most recent earlier trace whose text is byte-identical (A15).
80. `cog process --only consolidate` prints "no pending handles" and exits 0 before writing any run records when the pending set is empty (A12).
81. ChatGPT roles are read from `message.author.role` with a fallback to top-level `message.role`; the real export only has the former.
82. Edge derivation chunks `IN (...)` lists at 400 ids so a 19k-message bulk import stays below SQLite's variable limit.
83. `links_to` edges are deleted by affected document ids (they are document-to-document edges, not trace edges).
84. With no `COG_EMBED_MODEL`, the consolidate phase is skipped entirely (no item_done, no fingerprints), so handles stay pending until an embedding model exists; `cog process` prints one line.
85. ChatGPT depth computation is iterative, so very deep real conversations cannot hit Python's recursion limit.
86. A6 real-import spot-check (2026-11-02): 20/20 sampled chat spans matched the raw export on role, trace text, span containment and export-md content; the 10-note half is pending because the vault has no notes yet.
87. Calibration batches use `--sample` rather than `--limit`, because the oldest traces have almost no earlier corpus for link candidates; A3 exists for this.
88. Extract and link phases process in bounded batches of `ITEM_BATCH = 32`, writing each item's assertions and `item_done` as its batch completes; this replaces the full-phase barrier that consumed tokens without any checkpoint on the full run.
