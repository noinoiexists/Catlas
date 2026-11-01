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
22. A server counts as rejecting `response_format` only on HTTP 400/404/422 whose message mentions `response_format` or `json_object`; it is then remembered for the client's lifetime.
23. `emb.text_sha` stores the span's `text_sha` for spans and `sha(normalize(label))` for handles; a changed hash triggers re-embedding.
24. FakeLLM embeddings: sha256(text) seeds `numpy.random.default_rng`, giving 64 normal draws normalized to unit length.
25. Search query tokenisation uses a small built-in English stopword set, drops tokens shorter than 3 chars, dedupes and caps at 16 tokens.
26. Result scores: FTS uses `1/(60+rank)`, semantic uses cosine, hybrid sums the two RRF weights, random uses 0.0.
27. `n_assertions` counts distinct assertions citing the span in any reference role; `handles` lists active `handle_member` labels from the `handle_labels` view.
28. Undated spans share the bucket `undated` for the per-quarter diversity cap.
29. `channels_in_range` is computed over the base-filtered row set (all filters applied).
30. `random` mode samples `limit` spans with `random.Random(seed)` and then applies diversification.
