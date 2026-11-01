# Decisions

Judgement calls where PLAN.md was ambiguous (`# DECISION:` in code), one line each.

1. Default `vocab.yaml` ships as package data `src/cog/vocab.yaml`; `cog init` copies it verbatim.
2. `cog init` is idempotent: it creates only missing files/dirs and leaves existing ones untouched.
3. Config is read from the environment at call time (`config.load()`), not import time, so tests can repoint `COG_HOME`.
4. `Store.commit` detects "nothing changed" with `git diff --cached --quiet` after `git add -A`.
5. `Store.append` takes kind strings `traces|spans|assertions|adjudications|runs`; assertions and adjudications are routed to `log/<kind>/YYYY-MM.jsonl` by each record's `ts`.
6. `cog init` creates empty `traces.jsonl`, `spans.jsonl` and `log/runs.jsonl` so the layout of §4.2 exists on disk; readers also tolerate missing files.
