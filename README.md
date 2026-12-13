# Catlas

### A cognitive atlas built from the traces you leave behind.

You have already written a great deal about how you think — in chats with machines, in notes, in
half-finished fragments. Most of it is scattered, unsearchable, and silently rewritten by the tools
that hold it. Catlas gathers those traces into one immutable record, then builds *careful, cited,
reviewable* interpretations on top of them.

The system is called **COG**. Its command is `cog`.

> It does not remember for you. It keeps the evidence.

---

## The premise

A model that answers questions about your thinking is only as honest as its memory of you. Most
systems blur the line between what you actually wrote and what a model concluded about you — and
then present the conclusion with the confidence of a fact.

Catlas is built on the opposite conviction: **the record and the interpretation must never be
confused.** Your messages, notes, and dated self-reports are preserved exactly, forever. The
machine's readings of them are hypotheses — attributed, dated, quoted, and reversible. The person
is the only authority.

This is not a second brain. It is a *first record*: a place where the evidence of a mind's activity
is kept intact, so that any interpretation — human or machine — can be held to it.

---

## The compact

These are not guidelines. They are enforced in the schema, the validator, and the test suite.

1. **The system holds traces of you, never you.** It stores what you wrote. It never claims to
   represent your mind.
2. **Statements about your inner life exist only as self-reports you wrote**, each dated, each
   authoritative for its moment — and none erasing an earlier one.
3. **Canonical files are append-only and content-addressed.** Nothing is rewritten or truncated.
   Machine output never enters a trace.
4. **Every machine assertion cites exact quotes**, checked mechanically. A fabricated quote is a
   rejected assertion, not a plausible sentence.
5. **Every interpretation carries its author**: which agent, which model, which prompt hash, which
   run — and a status that is computed, never stored as a mutable truth.
6. **Absence of evidence is not evidence of absence.** Every search and negative claim carries its
   scope and coverage.
7. **Agents cannot rewrite history.** They cannot supersede assertions. Only you can, by review.
8. **AI-assistant text is never treated as your thought.** Authorship is tracked span by span.
9. **Handles are provisional.** Nothing is ever merged automatically; a grouping earns its status
   through your endorsement.
10. **Everything derived can be rebuilt** — deterministically, without an LLM. The record is the
    source; the index is only a view.

The full constitution lives in [PLAN.md §1](PLAN.md).

---

## What it refuses to be

No web UI. No graph database. No autonomous daemon. No personality profile. No "you are
fundamentally a…" machine. No silent merges, no self-authored history, no unquoted claims.

The refusal is the design. A system that could say anything about you is a system whose record
cannot be trusted.

---

## How it works

```
  your exports / vault / fragments
              │
              ▼
      ┌───────────────┐
      │  importers    │   ChatGPT · Claude · Obsidian · plain text · CLI
      └───────────────┘
              │
              ▼
   immutable traces + spans        canonical, append-only, git-committed
   content-addressed blobs         (never rewritten, never truncated)
              │
              ▼
   derived projection              SQLite + FTS5, rebuildable, no LLM required
              │
              ▼
   processing pipeline             extract · link · consolidate
              │                     every claim quoted and validated
              ▼
   human review                    endorse · reject · refine · unsure
              │
              ▼
   MCP server                      seven read tools + one write proposal
                                   scope-first, citation-first answers
```

- **Ingestion** segments each trace deterministically and records exact character offsets.
- **Projection** builds a relational and full-text index that can be deleted and rebuilt at any
  time, yielding identical ordered table dumps.
- **Processing** reads canonical spans and proposes units, relations, handles, tensions, and
  authorship notes. Each proposal passes a validator: unknown IDs, missing quotes, invalid
  predicates, and identity-style glosses are caught before anything is written.
- **Review** is the human bottleneck, by design. Proposals are queued by risk and confidence;
  every verdict is itself an append-only adjudication.
- **MCP** exposes the record to a model with instructions that forbid it from confusing the record
  with the person: cite spans, state scope, offer interpretations without asserting them.

---

## Quick start

Requirements: Python ≥ 3.12 and [uv](https://docs.astral.sh/uv/). Configuration is environment
only — there is no config file.

```bash
uv sync

export COG_HOME="$HOME/cogdata"        # canonical record home (its own git repo)
export COG_VAULT="$HOME/vault"         # optional: Obsidian vault / notes

uv run cog init

uv run cog import chatgpt ~/exports/chatgpt.zip
uv run cog import claude  ~/exports/claude.zip
uv run cog import vault                # uses COG_VAULT
uv run cog add "a fragment worth keeping"

uv run cog rebuild                     # deterministic derived index
uv run cog embed                       # optional; enables semantic search
uv run cog process --limit 40          # LLM proposals, validated and logged
uv run cog review                      # endorse / reject / refine
uv run cog status
uv run cog verify                      # integrity: nothing rewritten, nothing dangling
```

Point a model at it over MCP:

```bash
claude mcp add cog -- uv run --directory /path/to/Catlas cog mcp
```

For deep questions, use the built-in `investigate` prompt: restate the question against the
record, search in several ways, form competing readings, hunt counter-evidence, check base rates,
and answer in four sections — **SCOPE / IN THE RECORD / INTERPRETATION / NOT DETERMINABLE FROM
THE RECORD**.

### Configuration

| Variable | Purpose |
|---|---|
| `COG_HOME` | canonical data home (required) |
| `COG_VAULT` | notes vault, enables `import vault` and generated views |
| `COG_LLM_BASE_URL` | OpenAI-compatible endpoint for processing |
| `COG_LLM_API_KEY` | credential for that endpoint |
| `COG_LLM_MODEL` | model alias used by the pipeline |
| `COG_EMBED_MODEL` | embedding model; unset disables semantic search cleanly |
| `COG_LLM_CONCURRENCY` | parallel pipeline calls (default 4) |

No LLM is required to import, rebuild, search by keyword, review, verify, or export. The record
stands on its own.

---

## The repository

| Path | What lives there |
|---|---|
| `PLAN.md` | the binding specification — constitution, formats, pipeline, build order |
| `DECISIONS.md` | every judgement call the spec left open, one line each |
| `src/cog/` | the system: store, importers, projection, search, validator, pipeline, MCP |
| `tests/` | the contract, including `FakeLLM` — no test ever calls a real model |
| `data/`, `vault/`, `imports/`, `exports/` | local working data (ignored by git) |
| `calibration/` | real-data validation logs and review worklists |

The canonical record is *not* in this repository. It lives in `$COG_HOME` as its own git
repository, so the history of the archive is itself auditable.

---

## Where it stands

Build steps 1–9 are implemented and covered by tests. Step 10 — calibration on real exports — is
underway: import fidelity is spot-checked against the raw sources, relation proposals are being
reviewed for precision, and prompts are tuned until the record earns trust rather than assuming
it. The exit criteria are numeric, not vibes: reviewed-relation precision, authorship accuracy,
and exact-match spot checks against the source export.

The aim is not a finished product. It is a *trustworthy instrument* — one that gets more useful
as the record grows and more honest as the questions get harder.

---

## The wager

Your thinking is not a dataset, and this system will never pretend otherwise. But between the
chatter of daily tools and the silence of everything you never wrote down, there is a real,
fragile record of what you noticed, questioned, changed your mind about, and returned to.

Catlas exists to keep that record whole — and to let machines help you read it without ever
letting them speak as you.

**The trace is immutable. The interpretation is provisional. The person is the authority.**
