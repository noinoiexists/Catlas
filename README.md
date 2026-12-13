# Catlas

### A cognitive atlas of your mind

Every conversation, late-night thought, half-formed idea, and question leaves a trace of how you think. Over time, those traces become a record of your intellectual life unfolding. Except they're scattered across chat histories, notes, and forgotten files, often altered, buried, or lost.

**Catlas brings them together.** It turns the fragments of your thinking into a persistent, searchable, and auditable record, one you can revisit, explore, and use AI to make sense of.

The system is called COG, and the command is `cog`.

## Why this exists

Ask an AI model what kind of thinker you are, how your ideas have evolved, or what patterns run through your thoughts. It will give you an answer. It might even be remarkably insightful.

But how much of that answer comes from something you actually said, and how much comes from the model connecting dots, filling gaps, or simply guessing? The distinction is often invisible. A plausible interpretation can quietly become an assumed fact about you.

Catlas is built to prevent that.

It keeps **what you said** and **what a machine thinks it means** as two fundamentally separate things. Your original messages, notes, and dated self-reports are preserved as evidence. AI-generated interpretations live in a separate layer, accompanied by the exact passages they rely on, the model and prompt that produced them, and a review status determined by you.

This means a model can suggest that two ideas are connected, notice a recurring pattern, or offer a reading of something you wrote years ago. But it cannot quietly turn that interpretation into your history. You can inspect where it came from, challenge it, accept it, or leave it unresolved.


## What the system guarantees

These are enforced in the schema, the validator, and the test suite. They are not aspirations.

1. It stores traces of you, not a model of you. Nothing claims to represent your mind.
2. Statements about your inner life exist only as self-reports you wrote. Each one is dated, and a
   newer one does not erase an older one.
3. Canonical files are append-only and content-addressed. No code path rewrites or truncates them,
   and machine output never enters a trace.
4. Every machine claim cites exact quotes, checked mechanically. A fabricated quote gets rejected,
   not smoothed over.
5. Every interpretation records its author: agent, model, prompt hash, run. Its status is computed
   from your adjudications, never stored as a mutable truth.
6. Searches and negative claims carry their scope and coverage. Not finding something is not
   evidence that it isn't there.
7. Agents cannot rewrite history or supersede assertions. Only you can, through review.
8. AI-assistant text is never treated as your thought. Authorship is tracked span by span.
9. Handles are provisional. Nothing is merged automatically.
10. Anything derived can be rebuilt from the canonical record, deterministically and without an LLM.

The full version is in [PLAN.md §1](PLAN.md).

## What it doesn't do

No web UI. No graph database. No background daemon. No personality profile. It will not tell you
who you "really" are, and it will not merge two ideas because their embeddings happen to be close.

None of that is an oversight. The limits are what make the rest worth trusting.

## How it works

```
  your exports, notes, fragments
              |
              v
      +---------------+
      |   importers   |   ChatGPT, Claude, Obsidian, plain text, CLI
      +---------------+
              |
              v
   immutable traces and spans      append-only, content-addressed, git-committed
   raw source blobs                never rewritten, never truncated
              |
              v
   derived projection              SQLite with FTS5, rebuildable without an LLM
              |
              v
   processing pipeline             extract, link, consolidate
              |                     every claim quoted and validated
              v
   human review                    endorse, reject, refine, unsure
              |
              v
   MCP server                      seven read tools, one write proposal
                                   answers with scope and citations first
```

Ingestion cuts each trace into spans at exact character offsets using a frozen segmenter. The
projection builds a relational and full-text index you can delete and rebuild whenever you want,
and you get the same ordered tables back. Processing reads canonical spans and proposes units,
relations, handles, tensions, and authorship notes. Every proposal goes through a validator first,
so unknown IDs, missing quotes, invalid predicates, and identity-style glosses get caught before
they are written. Review is where you accept, reject, or refine those proposals, and each verdict
becomes its own append-only record. The MCP server exposes all of it to a model with instructions
that make the record/person distinction hard to ignore.

## Quick start

You need Python 3.12 or newer and [uv](https://docs.astral.sh/uv/). Configuration is
environment-only, so there is no config file to hunt down.

```bash
uv sync

export COG_HOME="$HOME/cogdata"        # canonical record home, its own git repo
export COG_VAULT="$HOME/vault"         # optional: Obsidian vault or notes folder

uv run cog init

uv run cog import chatgpt ~/exports/chatgpt.zip
uv run cog import claude  ~/exports/claude.zip
uv run cog import vault                # uses COG_VAULT
uv run cog add "a fragment worth keeping"

uv run cog rebuild                     # deterministic derived index
uv run cog embed                       # optional, enables semantic search
uv run cog process --limit 40          # LLM proposals, validated and logged
uv run cog review                      # endorse, reject, refine
uv run cog status
uv run cog verify                      # check that nothing was rewritten or left dangling
```

To query it from a model, register the MCP server:

```bash
claude mcp add cog -- uv run --directory /path/to/Catlas cog mcp
```

For open-ended questions, use the built-in `investigate` prompt. It makes the model restate the
question against the record, search several ways, form competing readings, look for
counter-evidence, check base rates, and answer in four sections: SCOPE, IN THE RECORD,
INTERPRETATION, NOT DETERMINABLE FROM THE RECORD.

### Configuration

| Variable | Purpose |
|---|---|
| `COG_HOME` | canonical data home (required) |
| `COG_VAULT` | notes vault, enables vault import and generated views |
| `COG_LLM_BASE_URL` | OpenAI-compatible endpoint for processing |
| `COG_LLM_API_KEY` | credential for that endpoint |
| `COG_LLM_MODEL` | model alias used by the pipeline |
| `COG_EMBED_MODEL` | embedding model; leave it unset to disable semantic search |
| `COG_LLM_CONCURRENCY` | parallel pipeline calls, default 4 |

You don't need an LLM to import, rebuild, search by keyword, review, verify, or export. The record
works on its own.

## What's in the repo

| Path | What lives there |
|---|---|
| `PLAN.md` | the binding spec: constitution, formats, pipeline, build order |
| `DECISIONS.md` | every judgement call the spec left open, one line each |
| `src/cog/` | store, importers, projection, search, validator, pipeline, MCP server |
| `tests/` | the contract, including `FakeLLM`; no test calls a real model |
| `data/`, `vault/`, `imports/`, `exports/` | local working data, ignored by git |
| `calibration/` | real-data checks and review worklists |

The canonical record is not in this repository. It lives in `$COG_HOME` as its own git repo, so the
archive has its own auditable history.

## Where it stands

Steps 1 through 9 are built and tested. Step 10 is the part that actually decides whether any of
this is good: importing real exports and checking the output against the sources. The import
fidelity checks pass on sampled chat spans so far, relation proposals are being reviewed for
precision, and prompts get revised when they don't hold up. It is slower and less fun than writing
the system, and it is the only way to know whether the thing works.

I don't think a tool like this is ever finished. The useful version is one that gets a little more
trustworthy with use and stays honest when the questions get harder.

## A closing note

None of this makes the system smart. It makes it accountable. You get fewer confident answers, and
in exchange every answer can be traced back to something you actually wrote. For a record of your
own thinking, that seems like the right trade.

The trace stays fixed. The reading can change. You get the final say.
