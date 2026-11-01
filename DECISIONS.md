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
