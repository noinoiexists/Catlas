## 0. Instructions for the coding agent (read first, binding)

1. Build **in the order of §20**. After each step, run `uv run pytest -q`. Don't move to the next step while any test fails.
2. **Don't add features, commands, dependencies, config options or abstractions that aren't in this document.** No plugin systems, no web servers, no ORMs, no async frameworks, no Docker files.
3. If the spec is ambiguous, pick the simplest interpretation that keeps the invariants in §1. Mark it in code with `# DECISION:` and add a line to `DECISIONS.md`.
4. The invariants in §1 are requirements, not guidelines. If any instruction seems to conflict with them, the invariants win.
5. Never call a real LLM in tests. Use the `FakeLLM` in §19.
6. Keep modules small and plain: functions and Pydantic models.
7. Python ≥ 3.12. Manage with `uv`. Allowed runtime deps: `pydantic>=2`, `openai>=1`, `numpy`, `pyyaml`, `typer`, `mcp`. Dev dep: `pytest`. Use stdlib `sqlite3`, `hashlib`, `difflib`, `json`, `fcntl`, `zipfile`, `subprocess` (for git).
8. The code must run unchanged on Linux (devcontainer) and macOS (host).

## 1. Constitution (invariants)

Definitions: **B** is the person's actual cognition, which the system cannot access. **Trace** is an immutable artifact the person produced or received (a chat message, a note revision, a fragment). **Span** is a region of a trace. **Assertion** is any statement about spans, handles or other assertions. **M** is everything this system holds or derives.

| ID | Invariant | Where enforced |
|---|---|---|
| I1 | M contains traces of B, never B. No data structure claims to represent the person's mind. | Schema: assertion `level` ∈ {`record`,`world`} only |
| I2 | Statements about the person's mind exist **only** as `self_report` traces the person wrote, each dated. They're authoritative for their date and never overwrite earlier traces. | Importers; validator V1 |
| I3 | Traces and spans are immutable and content-addressed. Machine output is never written into a trace. | `store.py` append-only API |
| I4 | Canonical files are append-only. Status (endorsed, rejected…) is **computed**, never stored as a mutable field. | Store API, SQL views, `cog verify` |
| I5 | Every agent assertion cites spans with **exact quotes**, checked mechanically. | Validator V2 |
| I6 | Absence of evidence isn't evidence of absence. Query outputs carry scope and coverage. | MCP tool contracts |
| I7 | Interpretations stay distinguishable from observations: `by` (agent/user, model, prompt hash, run), `grade` and computed status on every assertion. | Schema |
| I8 | Agents can't rewrite history. They can't supersede assertions. Only the user can, through review. | Validator V8 |
| I9 | Vocabulary is versioned and fallible. `unmapped:<label>` predicates are always allowed for units and relations. | Validator V4, `vocab.yaml` |
| I10 | Derived data (`derived/`) can be rebuilt from canonical data, deterministically, without LLM calls. Embeddings are a cache. | `cog rebuild`, tests |
| I11 | Identity-style language ("you are a…", "deep down…") in machine glosses gets flagged. | Validator lint L1 |
| I12 | AI-assistant text is never treated as the person's thought. Authorship is tracked per span. | Importers, segmenter, validator V6 |

## 2. Scope

**In scope:** importers (ChatGPT, Claude, Obsidian vault, plain text, CLI fragments), canonical append-only store with git autocommit, deterministic segmentation, SQLite projection (FTS5 + relational) plus embedding cache, hybrid search, validator, LLM processing pipeline (extract, link, consolidate), CLI review, MCP server (8 tools, server instructions, 1 prompt), generated Obsidian views, Markdown export, integrity verification.

**Out of scope (don't build):** web UI, graph DB, vector DB, scheduling daemons, file watchers, model routing, audio/OCR, email/browser capture, redaction tooling, multi-user anything, GraphRAG summaries, automatic merging of anything.

## 3. Configuration

Environment variables only. There is no config file.

| Var | Required | Example |
|---|---|---|
| `COG_HOME` | yes | `/workspace/cogdata` |
| `COG_VAULT` | no | `/workspace/vault` |
| `COG_LLM_BASE_URL` | for LLM/embeddings | `http://host.docker.internal:4000/v1` |
| `COG_LLM_API_KEY` | for LLM/embeddings | `sk-...` |
| `COG_LLM_MODEL` | for LLM | `cog-main` (LiteLLM alias) |
| `COG_EMBED_MODEL` | for embeddings | `cog-embed` |
| `COG_LLM_CONCURRENCY` | no (default 4) | `4` |

At startup, check that SQLite has FTS5 (`CREATE VIRTUAL TABLE temp.t USING fts5(x)`) and fail with a clear message if not.

## 4. Layouts

### 4.1 Code repo
```
cog/
  pyproject.toml          # [project.scripts] cog = "cog.cli:app"
  CLAUDE.md  PLAN.md  DECISIONS.md
  src/cog/
    config.py  models.py  ids.py  store.py  segment.py
    importers/{chatgpt.py, claude.py, vault.py, text.py}
    projection.py  embed.py  search.py  llm.py  validator.py
    pipeline/{extract.py, link.py, consolidate.py, prompts.py, run.py}
    review.py  views.py  exporting.py  verify.py  mcp_server.py  cli.py
  tests/{fixtures/, test_*.py}
```

### 4.2 Data home (`$COG_HOME`, its own git repo, created by `cog init`)
```
$COG_HOME/
  .git/  .gitignore          # contains: derived/  .lock
  blobs/<sha[:2]>/<sha256>.<ext>   # raw source files exactly as imported
  traces.jsonl
  spans.jsonl
  log/assertions/YYYY-MM.jsonl
  log/adjudications/YYYY-MM.jsonl
  log/runs.jsonl
  prompts/<sha256>.txt       # every prompt text ever used
  vocab.yaml                 # copied from package default by init
  known_gaps.md              # human-written; template created by init
  derived/index.sqlite       # rebuildable
  derived/embeddings.sqlite  # cache; survives rebuild
```

`known_gaps.md` template:
```markdown
# Known gaps in the record
Write things the system cannot see. This file is shown to every model that queries COG.
- Chat history before <date> not captured.
- Note revision history before first `cog import vault` is unknown (only latest content captured).
- Conversations with people, reading without highlights, and thinking never written down are not in the record.
```

## 5. Canonical record formats (`models.py`, Pydantic v2, `extra="forbid"`)

```python
Role = Literal["self", "ai_assistant", "external_human", "unknown"]
Precision = Literal["exact", "day", "month", "approx", "unknown"]

class Trace(BaseModel):
    id: str                       # see §6
    kind: Literal["chat_message", "note_revision", "fragment", "self_report", "document"]
    channel: str                  # "chatgpt" | "claude" | "vault" | "cli" | "import:<label>"
    document: str                 # "chatgpt:<conv_id>" | "claude:<uuid>" | "vault:<relpath>" | "cli:<trace_id>" | "import:<blob_sha>"
    document_title: str | None = None
    locator: str                  # message id | relpath | ""
    parent: str | None = None     # previous message in chat tree, or previous revision of note
    role: Role                    # author of the trace per source structure
    on_main_path: bool = True     # False for ChatGPT side branches
    expressed_at: str | None      # ISO-8601 UTC "2024-03-11T22:14:00Z"
    expressed_at_precision: Precision
    refers_to_time: str | None = None
    recorded_at: str              # when imported
    capture_mode: Literal["deliberate", "bulk_import"]
    source_blob: str | None = None
    text: str                     # line endings normalized to \n; otherwise verbatim
    meta: dict = {}

class Span(BaseModel):
    id: str
    trace: str
    document: str
    seq: int                      # order within trace, from 0
    start: int; end: int          # char offsets into trace.text; text == trace.text[start:end]
    text: str
    author: Role                  # trace.role, except blockquote blocks → "external_human"
    text_sha: str                 # sha256 of normalize(text)
    segmenter: Literal["seg1"] = "seg1"

class AgentRef(BaseModel):
    kind: Literal["agent", "user"]
    agent: str | None = None      # "extract-1", "link-1", "consolidate-1", "mcp:<client>", None for user
    model: str | None = None
    prompt_sha: str | None = None
    run: str | None = None

class Evidence(BaseModel):
    span: str
    quote: str

class Scope(BaseModel):
    time_range: tuple[str, str]
    channels: list[str]

class CounterEvidence(BaseModel):
    queries: list[str]
    spans: list[Evidence] = []
    summary: str

class Assertion(BaseModel):
    id: str
    ts: str
    by: AgentRef
    level: Literal["record", "world"]
    type: Literal["unit", "relation", "handle_label", "handle_member", "handle_identity",
                  "authorship", "hypothesis", "challenge"]
    predicate: str
    subtype: str | None = None
    subject: list[str]            # span / handle / assertion ids
    object: list[str] = []
    grade: Literal["explicit", "inferred"] = "inferred"
    evidence: list[Evidence] = []
    gloss: str | None = None
    label: str | None = None      # handle_label only
    confidence: float | None = None
    scope: Scope | None = None
    counter_evidence: CounterEvidence | None = None
    supersedes: str | None = None
    vocab_version: str
    lint: list[str] = []

class Adjudication(BaseModel):
    id: str
    ts: str
    target: str                   # assertion id
    verdict: Literal["endorse", "reject", "refine", "unsure"]
    note: str | None = None
    replacement: str | None = None   # id of user assertion created by refine

class RunRecord(BaseModel):
    id: str; ts: str
    event: Literal["run_start", "item_done", "run_end"]
    agent: str
    model: str | None = None
    prompt_sha: str | None = None
    trace: str | None = None                 # item_done
    judged_pairs: list[tuple[str, str]] = [] # item_done (link agent)
    errors: list[str] = []
    usage: dict = {}                         # tokens in/out, calls
```

### 5.1 `vocab.yaml` (package default, version "1")
```yaml
version: "1"
unit_types:
  question: "raises or poses a question"
  idea: "proposes an idea, hypothesis or possibility"
  intuition: "expresses a hunch or not-yet-articulated sense"
  claim: "asserts something as true"
  framework_use: "applies a named framework, model or method"
  analogy: "draws a comparison between different domains"
  doubt: "expresses uncertainty or skepticism"
  plan: "states an intention to investigate or do something"
  observation: "reports something noticed"
  assent_only: "merely agrees with preceding text without adding content"
relations:                      # subject = later span, object = earlier span
  develops: "extends or elaborates the earlier idea"
  revises: "changes the position expressed earlier"
  restates: "expresses substantially the same content again"
  answers: "addresses a question raised earlier"
  reopens: "raises again a question the earlier span treated as settled"
  applies_framework: "applies an approach used earlier to different subject matter"
  analogous_to: "shares structure with the earlier span across different subject matter"
  in_tension_with: "pulls against the earlier span"
  part_of_same_project: "contributes to the same project or investigation"
  takes_up_ai_suggestion: "adopts or builds on an idea first stated by an AI assistant"
  pushes_back_on: "disputes an AI assistant's statement"
tension_subtypes: [logical_contradiction, pragmatic_tension, diachronic_change, context_dependent]
handle_kinds: [question, idea, framework, project, motif, unknown]
handle_identity: [same_as, narrower_than]
authorship: [likely_external_text]
challenge: [factual_dispute]
hypothesis: [pattern]
handle_member: [member_of]
```

## 6. IDs and determinism (`ids.py`)

- `sha(s) = hashlib.sha256(s.encode()).hexdigest()`
- `normalize(t)`: NFKC, lowercase, curly quotes to straight, en/em dash to `-`, collapse whitespace, strip.
- Trace id: `"tr_" + sha(f"{channel}\n{document}\n{locator}\n{parent or ''}\n{text}")[:20]`. Including `parent` means a note reverted to old content still gets a new revision id.
- Span id: `"sp_" + sha(f"{trace_id}:{start}:{end}")[:16]`
- Assertion / adjudication / run / handle ids: `prefix + f"{int(time.time()*1000):012x}" + secrets.token_hex(4)` with prefixes `as_`, `adj_`, `run_`, `hd_`.
- Blob: `sha256(bytes)` of the raw file.
- Every timestamp is UTC ISO-8601 with a `Z` suffix.

## 7. Store (`store.py`)

- `append(kind, records)`: takes the file lock (`fcntl.flock` on `$COG_HOME/.lock`), appends JSON lines (`model_dump_json()`), fsyncs. Assertions and adjudications go to the monthly file given by `ts`. No function in the codebase may rewrite or truncate a canonical file.
- `put_blob(path_or_bytes, ext) -> sha`: writes only if absent.
- `iter_traces()`, `iter_spans()`, `iter_assertions()`, `iter_adjudications()`, `iter_runs()` read all files in sorted order.
- `save_prompt(text) -> sha`: writes `prompts/<sha>.txt` if absent.
- `commit(message)`: runs `git add -A` and `git commit -q -m message` inside `$COG_HOME`. If nothing changed, it does nothing. Every CLI command that writes calls this at the end.
- After appending, writers also call `projection.ingest(records)` (§9) so the index stays current without a full rebuild.

## 8. Ingestion

### 8.1 Segmenter (`segment.py`, version `seg1`, frozen)
```
segment(text, base_author) -> list[(start, end, author)]
1. Split into blocks on runs of ≥1 blank line. Never split inside ``` fences. Track exact offsets.
2. Block author = "external_human" if every non-empty line starts with ">", else base_author.
3. Merge consecutive blocks with the same author while merged length ≤ 900 chars.
4. Split any block > 1800 chars at the boundary (". ", "? ", "! ", "\n") nearest to 1200 chars; repeat.
5. Trim whitespace by adjusting offsets; drop empty spans.
Assert text[start:end] == span.text for every span.
```

### 8.2 ChatGPT importer (`cog import chatgpt PATH`, accepts `.zip` or `conversations.json`)
- Store raw `conversations.json` as a blob.
- For each conversation: `conv_id = conv.get("conversation_id") or conv["id"]`, `title`, `mapping`, `current_node`.
- Main path: walk `parent` from `current_node` up to the root. Those node ids have `on_main_path=True`.
- Skip a node if it has no `message`, if role ∈ {system, tool}, if `metadata.is_visually_hidden_from_conversation` is true, if content_type ∉ {`text`, `multimodal_text`}, or if the text is empty after joining.
- Text: join `content.parts`. String parts stay as they are. Dict parts become `[non-text content: <content_type or 'attachment'>]`.
- Role: user → `self`, assistant → `ai_assistant`.
- `parent` = trace id of the nearest kept ancestor. Process nodes in topological order from the root so parent ids already exist.
- `expressed_at` = `message.create_time` (unix float) converted to ISO, precision `exact`. If missing, use the conversation's `create_time` with precision `approx`.
- `kind=chat_message`, `capture_mode=bulk_import`, `locator=node id`.
- Idempotent: skip traces whose id already exists. Print counts (new, skipped, ignored by reason). Unknown structures are logged and skipped, never fatal.

### 8.3 Claude importer (`cog import claude PATH`, `.zip` or `conversations.json`)
- Conversation `uuid`, `name`, `chat_messages` in order. Text = join of `content[*].text` where `type=="text"`, falling back to `text`. Sender `human` → `self`, `assistant` → `ai_assistant`.
- `parent` = trace id of `parent_message_uuid` if present, otherwise the previous message. `expressed_at` = message `created_at`, precision `exact`. Attachments are ignored (count them in the output).

### 8.4 Vault importer (`cog import vault`, uses `COG_VAULT`)
- All `*.md` files except those under `_generated/`, `.obsidian/`, `.trash/`.
- `document = "vault:<relpath>"`. Find the latest existing trace for that document (the one with no trace naming it as parent). If the text equals the latest text, skip. Otherwise append a new trace with `parent` = latest id.
- `kind = "self_report"` if relpath starts with `self/`, otherwise `note_revision`. `role=self`, `capture_mode=deliberate`, `document_title` = filename stem.
- `expressed_at`: for a document's first trace, if frontmatter has `created:` or `date:`, use it with precision `day`. Otherwise use file mtime with precision `approx` and `meta={"initial_backfill": true}`. Later revisions use mtime with precision `exact`.
- Deleted or renamed files are not tracked. A rename starts a new document.

### 8.5 Text import and fragments
- `cog import text PATH --channel LABEL [--title T] [--date YYYY-MM-DD] [--author self|external_human] [--refers-to TEXT]`: stores the blob, creates one trace with `kind=document`, `document="import:<blob sha>"`, precision `day` if `--date` is given, otherwise `unknown`.
- `cog add "TEXT" [--self-report] [--refers-to TEXT]`: `kind=fragment` or `self_report`, `channel=cli`, `document="cli:<trace id>"` (compute the id with `document="cli"` first, then set it), `expressed_at=now` with precision `exact`, `capture_mode=deliberate`.

After any import: segment the new traces, append the spans, ingest, commit.

## 9. Projection (`projection.py`, `derived/index.sqlite`)

`cog rebuild` deletes `index.sqlite`, creates the schema, and ingests all canonical records in file order. `ingest(records)` uses the same code path, so rebuild and incremental results are identical. Use WAL mode.

```sql
CREATE TABLE traces(id TEXT PRIMARY KEY, kind, channel, document, document_title, locator, parent,
  role, on_main_path INT, expressed_at, precision, refers_to_time, recorded_at, capture_mode,
  source_blob, text, meta_json);
CREATE TABLE spans(id TEXT PRIMARY KEY, trace, document, seq INT, start INT, "end" INT, text,
  author, text_sha, channel, kind, on_main_path INT, expressed_at,
  canonical_id TEXT, is_canonical INT, in_current INT, first_seen_at TEXT);
CREATE VIRTUAL TABLE spans_fts USING fts5(span_id UNINDEXED, text, tokenize='porter unicode61');
CREATE TABLE assertions(id TEXT PRIMARY KEY, ts, by_kind, agent, model, run, level, type, predicate,
  subtype, grade, confidence REAL, gloss, label, supersedes, json);
CREATE TABLE assertion_refs(assertion, role, ref, quote);   -- role: subject|object|evidence|counter
CREATE TABLE adjudications(id TEXT PRIMARY KEY, ts, target, verdict, note, replacement);
CREATE TABLE edges(src, dst, kind);          -- next_in_trace | reply | revision_of | links_to
CREATE TABLE processed(agent, trace, run);
CREATE TABLE judged_pairs(a, b);
CREATE INDEX ... on spans(document), spans(canonical_id), assertion_refs(ref), assertion_refs(assertion),
  adjudications(target), assertions(supersedes), edges(src), edges(dst);

CREATE VIEW assertion_status AS
SELECT a.id,
  CASE WHEN EXISTS (SELECT 1 FROM assertions b WHERE b.supersedes = a.id) THEN 'superseded'
  ELSE COALESCE((SELECT CASE d.verdict WHEN 'endorse' THEN 'endorsed' WHEN 'reject' THEN 'rejected'
                        WHEN 'refine' THEN 'refined' ELSE 'unsure' END
                 FROM adjudications d WHERE d.target = a.id ORDER BY d.ts DESC LIMIT 1), 'proposed')
  END AS status
FROM assertions a;

CREATE VIEW handle_labels AS     -- latest non-rejected label per handle
SELECT r.ref AS handle, a.label, a.predicate AS kind, a.ts, a.id AS assertion
FROM assertions a JOIN assertion_refs r ON r.assertion = a.id AND r.role = 'subject'
JOIN assertion_status s ON s.id = a.id
WHERE a.type = 'handle_label' AND s.status NOT IN ('rejected', 'superseded')
  AND a.ts = (SELECT MAX(a2.ts) FROM assertions a2 JOIN assertion_refs r2 ON r2.assertion = a2.id
              JOIN assertion_status s2 ON s2.id = a2.id
              WHERE a2.type = 'handle_label' AND r2.ref = r.ref AND s2.status NOT IN ('rejected','superseded'));

CREATE VIEW coverage_monthly AS
SELECT t.channel, substr(t.expressed_at, 1, 7) AS month, COUNT(*) AS traces,
  SUM(t.role = 'self') AS self_traces, SUM(CASE WHEN t.role = 'self' THEN length(t.text) END) AS self_chars
FROM traces t GROUP BY 1, 2;
```

**Derived span fields.** Recompute them for the affected document after each ingest.
- `canonical_id`: the earliest span (by trace `expressed_at`, then seq) in the same document with the same `text_sha`. `is_canonical = (id == canonical_id)`.
- `in_current`: for vault documents, 1 if `text_sha` appears in the document's latest revision. For everything else, 1.
- `first_seen_at`: `expressed_at` of the canonical span.
- Only canonical spans go into `spans_fts`.

**All processing, assertions and search use canonical spans.** Text that was later deleted from a note stays findable with `include_noncurrent`.

**Edges.**
- `next_in_trace`: span seq i → i+1.
- `reply`: last span of the parent trace → first span of the child (chat).
- `revision_of`: trace → parent trace (notes).
- `links_to`: `vault:` document → document, from `[[Target]]` / `[[Target|alias]]` in current revisions, resolved by filename stem. Unresolved targets are dropped.

`processed` and `judged_pairs` are filled from `item_done` run records.

## 10. Embeddings and search

### 10.1 `embed.py`
- `derived/embeddings.sqlite`: `emb(key TEXT, model TEXT, text_sha TEXT, dim INT, vec BLOB, PRIMARY KEY(key, model))`. Vectors are L2-normalized float32.
- Span key = span id. Handle key = `hd:<handle_id>`, where the text is the label and `text_sha` is the label hash. Re-embed when the hash changes.
- Embedding input for a span (deterministic):
  ```
  {document_title or ""} | {first_seen_at[:10] or "undated"} | {author}
  [Context: last 300 chars of parent trace text, if chat]
  {span text}
  ```
- `cog embed` embeds every canonical span and handle label that's missing, in batches of 64. `rebuild` never touches this file.

### 10.2 `search.py`
```python
def search(query=None, mode="hybrid", author="self", kinds=None, channels=None,
           time_from=None, time_to=None, handle_id=None, include_noncurrent=False,
           include_side_branches=False, before=None, exclude_documents=(),
           limit=20, diversify=True, seed=0) -> dict
```
- Base filter: canonical spans; `in_current=1` unless `include_noncurrent`; `on_main_path=1` unless `include_side_branches`; `author` filter (`"any"` disables it); kinds, channels and time filters apply to `first_seen_at`; `before` means `first_seen_at < before`; `handle_id` restricts to spans with an active `member_of` assertion.
- `fts`: tokenize the query, drop stopwords and tokens shorter than 3 chars, keep at most 16 tokens, quote each, join with OR, order by `bm25`, top 100.
- `semantic`: embed the query, cosine against the in-memory matrix of filtered spans, top 100. Cache the matrix by embeddings file mtime.
- `hybrid`: reciprocal rank fusion of fts and semantic (`score = Σ 1/(60+rank)`). If embeddings or the endpoint aren't available, fall back to fts and set `embeddings_used=false`.
- `random`: uniform sample over filtered spans using `random.Random(seed)`.
- Diversify: at most 3 results per document, and at most `ceil(limit/3)` per calendar quarter, filling from lower ranks.
- Return:
```json
{"results": [{"span_id","text","author","channel","kind","document","document_title",
              "first_seen_at","precision","trace_id","handles":[labels],"n_assertions","score"}],
 "scope": {"filters": {...}, "mode_used": "...", "embeddings_used": true,
           "channels_in_range": {"chatgpt": {"first": "...", "last": "..."}, ...},
           "note": "Results cover only captured traces. Absence here is not absence in the person's thinking."}}
```
Truncate `text` to 700 chars, with `"truncated": true` where that happens.

## 11. LLM client (`llm.py`)

```python
class LLM:
    def __init__(self): # openai.OpenAI(base_url=COG_LLM_BASE_URL, api_key=COG_LLM_API_KEY)
    def chat_json(self, system: str, user: str, schema: type[BaseModel]) -> tuple[BaseModel, dict]:
        # temperature=0; try response_format={"type":"json_object"}; if the server rejects that param,
        # retry without it and remember for the session. Parse: strip ``` fences, take first '{' .. last '}',
        # json.loads, schema.model_validate. On parse/validation failure, retry up to 2 times, appending the
        # error message to the conversation. Return (obj, usage_dict). Raise LLMError after retries.
    def embed(self, texts: list[str]) -> list[list[float]]
```
The pipeline runs items in a `ThreadPoolExecutor(COG_LLM_CONCURRENCY)`. All canonical writes go through the store lock.

## 12. Validator (`validator.py`)

`validate(a: Assertion, ctx) -> (violations: list[str], lint: list[str])`. `ctx` gives span lookup, assertion lookup, existing handle ids and vocab. Writes happen only when there are no violations. Lint messages are stored in `a.lint` and never block a write.

| Rule | Check |
|---|---|
| V1 | `level` ∈ {record, world}. (The model forbids anything else. Keep an explicit check anyway, with a test.) |
| V2 | If `by.kind == "agent"`: `evidence` is non-empty, and for each item the span exists and `normalize(quote)` is a substring of `normalize(span.text)`, with `len(normalize(quote)) >= min(8, len(normalize(span.text)))`. |
| V3 | Every id in subject, object and evidence exists. Exception: a `handle_label` subject may be a new `hd_` id. |
| V4 | `predicate` is in the vocab list for the type (`unit` → unit_types; `relation` → relations; `handle_label` → handle_kinds; `handle_member` → member_of; `handle_identity` → handle_identity; `authorship`, `challenge`, `hypothesis` → their lists). For `unit` and `relation`, `unmapped:<1–40 chars>` is also allowed. `in_tension_with` requires `subtype` ∈ tension_subtypes. |
| V5 | `relation`: one subject span and one object span. For agents, evidence includes a quote from each. |
| V6 | `unit`, `handle_member`, `challenge`, `authorship`: subject spans have `author == "self"`. |
| V7 | `hypothesis`: `scope` present, ≥3 distinct evidence spans, `counter_evidence` present with ≥1 query. |
| V8 | Agents can't set `supersedes`. A user `supersedes` must point at an existing assertion. |
| V9 | `confidence` is None or in [0,1]. `gloss` ≤ 400 chars. `label` is required (3–80 chars) for `handle_label` only. |
| L1 | Case-insensitive lint regexes on gloss, label and counter_evidence.summary: `\byou (are|were) (a|an|the|someone)\b`, `\byour (personality|true self|identity|psyche|unconscious|subconscious)\b`, `\byou (really |truly |secretly |deeply |unconsciously |subconsciously )?(believe|want|think|feel|fear|desire|intend)\b`, `\b(deep down|at heart|fundamentally you)\b`, `\bthe (user|person) (is|believes|wants|feels|thinks)\b` |

## 13. Processing pipeline (`pipeline/`)

`cog process [--limit N] [--only extract|link|consolidate] [--yes]`

0. Run `cog embed` for anything missing.
1. Work items: traces whose canonical self-authored spans include at least one not yet processed by the agent (`processed` table), in chronological order of `expressed_at` (undated last). For note revisions, only canonical spans count, so unchanged text is never reprocessed.
2. Print the planned number of LLM calls (traces × 2 + estimated consolidations) and ask for confirmation unless `--yes`.
3. For each trace, run **extract**, then **link**. After the batch, run **consolidate** on the handles created in this run.
4. Write one `run_start` per agent, one `item_done` per trace per agent (includes `judged_pairs` and any errors), then `run_end` with total usage. Write each item's assertions and its `item_done` together, so a crash never leaves a processed item half-recorded.
5. Every proposed assertion goes through the validator. Invalid ones are dropped and their violations go into `item_done.errors`.
6. Prompts are saved through `save_prompt`. `by = {kind: agent, agent: "extract-1" | "link-1" | "consolidate-1", model: COG_LLM_MODEL, prompt_sha, run}`.

### 13.1 Extract (one call per trace)

Input sections in the user message:
- `DOCUMENT: <title> | <date> | <channel>`
- `PRECEDING AI MESSAGE` (chat only, if the parent is `ai_assistant`): its spans as `[sp_id] text`, total truncated to 2000 chars.
- `SELF SPANS TO ANNOTATE`: `[sp_id] text`.
- `EXISTING HANDLES`: up to 25 entries as `[hd_id] (kind) label`, the most similar to the trace by cosine against handle label embeddings (all of them if there are 25 or fewer).

System prompt (store verbatim in `prompts.py`):
```
You annotate segments of one person's recorded intellectual activity (notes and messages they wrote).
You describe only what the text expresses. Never state or imply what the person believes, intends,
feels or is; never characterize their personality.

For each SELF span:
1. unit_types: zero or more of: {unit_types with definitions}. If none fits but the span has a clear
   intellectual role, give unmapped_label (1-4 words). Trivial spans (greetings, logistics) get nothing.
2. handles: recurring ideas, questions, frameworks, projects or motifs the span is substantially about.
   Prefer EXISTING HANDLES by id. Propose a new handle only if none covers it. New labels must be specific
   (e.g. "compression as a model of understanding"), never a discipline or generic topic ("philosophy",
   "AI"). Max 3 per span. Give new_kind from: {handle_kinds}.
3. external_text: true only if the span looks like text pasted from elsewhere rather than the person's
   own words; then give external_quote.
4. uptake (only if PRECEDING AI MESSAGE exists): takes_up_ai_suggestion if the span adopts or builds on
   an idea the AI stated; pushes_back_on if it disputes it. If the span merely agrees, use unit type
   assent_only instead.

Every quote must be copied verbatim from the indicated span, 8-200 characters.
Return JSON only:
{"spans":[{"span_id":"","unit_types":[],"unmapped_label":null,"external_text":false,
  "external_quote":null,"handles":[{"handle_id":null,"new_label":null,"new_kind":null,
  "quote":"","confidence":0.0}]}],
 "uptake":[{"span_id":"","ai_span_id":"","relation":"","quote":"","ai_quote":"","confidence":0.0}]}
```

Conversion to assertions:
- Each unit type becomes a `unit` assertion with evidence quote = the first 120 chars of the span, filled by code. `unmapped_label` becomes predicate `unmapped:<label>`.
- `external_text` becomes `authorship` / `likely_external_text`.
- An existing handle becomes `handle_member` (subject span, object handle).
- A new handle becomes a minted `hd_` id, plus a `handle_label` assertion (predicate=kind, label, evidence=quote), plus a `handle_member`. If the same new label (normalized) appears twice in one trace, it maps to one handle.
- Uptake becomes a `relation` (subject self span, object AI span, evidence from both).
- Any span id in the output that wasn't in the input gets dropped and logged.

### 13.2 Link (one call per trace; if a trace has more than 3 new spans, one call per group of 3)

Candidates: for each new span, `search(query=span.text, mode="hybrid", author="self", before=<span first_seen_at>, exclude_documents=[its document], diversify=True, limit=8)`. Remove pairs already in `judged_pairs`, take the top 4 per span, and cap the union at 10 per call.

User message: `NEW SEGMENTS` as `[sp_id] (date, title) text` and `EARLIER SEGMENTS` in the same format, each truncated to 900 chars.

System prompt:
```
You compare NEW segments written by a person with EARLIER segments the same person wrote, to find
intellectual relations worth recording for someone tracing how their thinking developed.
Most pairs have no such relation. Topical similarity alone is NOT a relation. When unsure, omit the pair.

Relations (subject = NEW, object = EARLIER):
{relations except takes_up_ai_suggestion/pushes_back_on, with definitions}
For in_tension_with, give subtype: logical_contradiction (cannot both hold), pragmatic_tension (pull in
different directions), diachronic_change (the position appears to have changed over time),
context_dependent (both can hold in different contexts). Prefer diachronic_change over
logical_contradiction when the segments are far apart in time.
grade = "explicit" only if the NEW segment itself states the connection; otherwise "inferred".
Describe only what the texts express; never characterize the person.
Quotes must be verbatim, 8-200 characters. gloss <= 30 words.
Return JSON only:
{"relations":[{"new_span_id":"","earlier_span_id":"","relation":"","subtype":null,"grade":"inferred",
  "quote_new":"","quote_earlier":"","gloss":"","confidence":0.0}]}
```
All presented pairs (new × candidates) are recorded in `judged_pairs`, whether or not a relation came back.

### 13.3 Consolidate (one call per handle created in this run that has similar existing handles)

Candidates are up to 5 existing handles with label-embedding cosine ≥ 0.75 that aren't already linked by a `handle_identity` assertion. For handle A and each candidate B, the message includes `[hd_id] (kind) label` and up to 3 member spans as `[sp_id] text`, truncated to 300 chars.

System prompt:
```
Decide whether handle A and each candidate handle B refer to the same recurring idea/question/framework
in one person's notes. same_as: a careful reader would call them the same thing differently worded.
narrower_than: one is a specific case of the other (give direction). Otherwise none. When unsure: none.
Give one verbatim quote (8-200 chars) from a member span of each handle supporting your judgment.
Return JSON only:
{"judgments":[{"candidate_handle_id":"","relation":"same_as|narrower_than|none",
  "direction":"a_narrower|b_narrower|null","span_a":"","quote_a":"","span_b":"","quote_b":"",
  "gloss":"","confidence":0.0}]}
```
`none` produces nothing. Other relations produce a `handle_identity` assertion (subject=[narrower or A], object=[broader or B]). **Nothing is ever merged automatically.** Handle groups (union-find) only use `same_as` edges with status `endorsed`.

## 14. Review CLI (`review.py`)

`cog review [--n 20] [--type all|relation|tension|handle|identity|authorship|hypothesis|challenge]`

- Queue: assertions with status `proposed`, excluding `unit` (too numerous; units can be queried but aren't reviewed by default). Sort by type weight (`handle_identity` 5, `in_tension_with` 4, `hypothesis` 4, `handle_label` 3, `challenge` 3, `relation` 2, `authorship` 2, `handle_member` 1) descending, then `abs(confidence - 0.6)` ascending, then `ts`.
- Display: type, predicate, subtype, confidence, agent and lint flags. For each referenced span, show date, channel, title and up to 500 chars with the quote in bold (ANSI). Then the gloss, or the label for handles.
- Input (letter + Enter): `e` endorse, `r` reject, `f` refine, `u` unsure, `s` skip, `q` quit.
- `f` asks for a note, then "new predicate/subtype (Enter to keep)". If a new predicate is given, create a user assertion (`by.kind=user`, `grade=explicit`, same refs and evidence, `supersedes` = original), validate it, and record an adjudication `refine` with `replacement`.
- Append each adjudication immediately. Commit at the end.

## 15. MCP server (`mcp_server.py`, `cog mcp`, FastMCP over stdio)

Tool functions must be plain Python functions that tests can call directly, with thin MCP wrappers on top. Every tool returns JSON-serializable dicts. Any tool response that involves temporal or negative claims includes a `scope` block like search does.

| Tool | Signature | Returns |
|---|---|---|
| `search` | as §10.2 (exposed params: query, mode, author, kinds, channels, time_from, time_to, handle_id, include_noncurrent, include_side_branches, limit, seed) | results + scope |
| `context` | `(id, window=2)`; `id` = span or trace | the span; ±window spans in its trace; parent and child traces (chat) as span lists; prior and next revision ids (notes); edges; active assertions referencing it (id, type, predicate, status, gloss) |
| `document` | `(document_id, diff=False, max_chars=20000)` | chat: ordered messages (role, date, span ids, text, `on_main_path`); notes: revisions (trace id, date, precision) plus the latest text, and unified diffs between consecutive revisions if `diff` |
| `handles` | `(query=None, handle_id=None, limit=50)` | list: label, kind, status, member count, first and last `first_seen_at`, possible-merge count. Detail: label history, members (span, quote, date, status, confidence), identity edges with status, endorsed group |
| `assertions` | `(about=None, type=None, predicate=None, status=None, include_rejected=False, limit=50)` | assertions with refs, evidence quotes, by, grade, confidence, status, lint |
| `timeline` | `(query=None, handle_id=None, granularity="month", channels=None)` | per period: matching self spans (FTS for query; membership for handle), total self spans, ratio, per-channel totals, plus scope. Use FTS, not semantic, so it's deterministic. |
| `coverage` | `(time_from=None, time_to=None)` | `coverage_monthly` rows, first and last date per channel, contents of `known_gaps.md`, counts of unprocessed traces per agent and unembedded spans |
| `propose` | `(assertion: dict, client="unknown")` | Forces `by={kind:"agent", agent:f"mcp:{client}", model: assertion.get("model")}`, assigns `id`, `ts` and `vocab_version`, drops any `supersedes`. If `type=="handle_label"` and the subject is `["hd_new"]`, mints an id. Validates, appends, ingests, commits. Returns `{ok, id, lint}` or `{ok:false, violations}`. |

The MCP server has **no** tool that writes traces, self-reports or adjudications. Only the person, through the CLI or the vault, can create those.

**Server `instructions` (verbatim):**
```
You are querying COG: a repository of selected traces of one person's intellectual activity (their notes,
messages, fragments, and dated self-reports). It is a partial, indirect record. It is not the person's mind.

1. Ground every claim about the person's thinking in cited spans as [sp_...]; quote exact text when wording matters.
2. Say what traces express and when ("a note first seen 2024-03 argues..."), never what the person believes,
   intends, feels, or is. Their self-understanding is authoritative; it appears here only as dated self_report
   traces (search kinds=["self_report"]), which never erase earlier traces.
3. Absence of evidence is not evidence of absence. Before any negative or temporal claim, call coverage and
   state the scope. Changes in volume over time may reflect capture habits, not interest.
4. Structure answers as: SCOPE / IN THE RECORD / INTERPRETATION (machine; give confidence and the status of any
   stored assertions used) / NOT DETERMINABLE FROM THE RECORD.
5. Searches default to text the person wrote. AI-assistant text is context, never the person's idea; if an idea
   first appears in an AI turn, say so.
6. 'proposed' assertions are unreviewed machine interpretations. 'rejected' ones show where the machine misread.
   Handles are provisional groupings, not established ideas; possible merges are unconfirmed.
7. You may challenge factual claims and point out inconsistencies between traces. You may not decide what the
   person "really" thinks, and you must not offer conclusions about personality or identity.
8. Write only via propose, only when the user asks or approves, always with verbatim quotes.
```

**MCP prompt `investigate(question)` (verbatim template):**
```
Investigate in COG: {question}
Protocol:
1. Restate the question as a question about the record. Call coverage for the relevant period.
2. Gather evidence with at least three differently worded searches; use handles, assertions, timeline and
   context as relevant. Read context around key spans before interpreting them.
3. Formulate 2-3 competing readings of the evidence.
4. For each reading, search specifically for counter-evidence; note the queries used.
5. Base-rate check for any claimed recurring pattern: search mode="random", limit=30, seed=1, and estimate how
   often the pattern appears in arbitrary spans.
6. Answer in the four-section structure; rate each reading weak/moderate/strong *within the record*.
7. Offer (do not perform) to save a reading via propose(type="hypothesis", predicate="pattern") with scope,
   evidence (>=3 spans) and counter_evidence.
```

## 16. Views and export

- `cog views` (skipped if `COG_VAULT` is unset): deletes and regenerates `$COG_VAULT/_generated/`.
  - `README.md`: "Generated machine interpretations. Do not edit. Regenerated by `cog views`."
  - `index.md`: handles sorted by member count, with kind, status and date range.
  - `handles/<slug>-<id[-6:]>.md`: frontmatter `generated: true`, a banner, label history, members in chronological order (date, channel, quote, status; vault notes linked as `[[relpath-without-.md]]`), relations among member spans, possible merges.
  - `tensions.md`: active `in_tension_with` assertions grouped by subtype, with both quotes and dates.
  - Rejected assertions are excluded.
- `cog export-md OUT_DIR`: one file per document. Chats render as `**You**` / `**AI**` turns with dates and `<!-- sp_... -->` before each span. Notes export their latest revision. Used for the evaluation baseline and portability.

## 17. Integrity tools

- `cog verify`: checks that every canonical line parses with its model, ids are unique, there are no dangling refs, V2 quotes hold for all agent assertions, every span equals `trace.text[start:end]`, and re-segmenting each trace with seg1 reproduces the stored spans. It also checks `git diff HEAD --numstat` on canonical `.jsonl` files and fails if any file shows deleted lines. Prints a report and exits non-zero on failure.
- `cog cite-check FILE`: finds `[sp_…]` citations, plus `"quote" [sp_…]` pairs, in a Markdown answer. Reports missing spans and quotes that don't match.

## 18. CLI reference (`cli.py`, Typer)

| Command | Effect |
|---|---|
| `cog init` | Create `$COG_HOME` structure, `vocab.yaml`, `known_gaps.md`, `.gitignore`, `git init`, initial commit |
| `cog import chatgpt PATH` / `claude PATH` / `vault` / `text PATH ...` | §8 |
| `cog add "TEXT" [--self-report] [--refers-to]` | §8.5 |
| `cog rebuild` | §9 |
| `cog embed` | §10.1 |
| `cog process [--limit] [--only] [--yes]` | §13 |
| `cog review [--n] [--type]` | §14 |
| `cog views` | §16 |
| `cog export-md OUT_DIR` | §16 |
| `cog verify` / `cog cite-check FILE` | §17 |
| `cog status` | Counts: traces by channel and role, spans, handles, assertions by type and status, unprocessed per agent, unembedded |
| `cog sync [--yes]` | `import vault` (if `COG_VAULT` is set), then `embed`, `process`, `views` |
| `cog mcp` | Start the MCP stdio server |

## 19. Tests

**Fixtures (`tests/fixtures/`), hand-written and small:**
- `chatgpt/conversations.json`: 2 conversations. One has an edited user message (two branches, `current_node` on one), a hidden system message, a tool message, a `multimodal_text` part containing a dict, and a message without `create_time`.
- `claude/conversations.json`: 1 conversation, 4 messages, one with an attachment.
- `vault/`: `a.md` (frontmatter `created: 2023-05-01`, a `[[b]]` link, a `>` blockquote paragraph), `b.md`, `self/now.md`, `_generated/x.md` (must be ignored).

**`FakeLLM`:** maps a prompt-agent name to a queue of canned JSON responses and records the calls. Its embeddings are deterministic: a hash of the text seeds a numpy RNG, producing 64-dim normalized vectors.

**Required tests:**
1. Ids are deterministic, and the trace id changes when the parent changes.
2. Segmenter: offsets are exact, the blockquote is `external_human`, fences are never split, long blocks get split.
3. ChatGPT import: roles, main-path flags, hidden/tool messages skipped, dict part placeholder, re-import adds 0 traces.
4. Claude import: 4 traces, parent chain correct.
5. Vault: `_generated` ignored; `self/` gives `self_report`; editing a file adds one revision with the correct parent; unchanged files add nothing; `canonical_id` / `in_current` / `first_seen_at` correct after an edit that deletes a paragraph; `links_to` edge exists.
6. Rebuild is deterministic: two rebuilds produce identical ordered dumps of every table.
7. Incremental `ingest` equals full rebuild.
8. Validator: fake quote rejected; unknown predicate rejected; `unmapped:` accepted; agent `supersedes` rejected; unit on an AI span rejected; hypothesis without counter-evidence rejected; `in_tension_with` without subtype rejected; identity phrasing lints but is accepted.
9. Status view: endorse, reject, refine-with-replacement (original becomes superseded) and latest-adjudication-wins.
10. Search: default excludes AI text and non-current text; `include_noncurrent` finds deleted paragraph text; random with the same seed returns the same results; diversify cap holds; falls back to fts when embeddings are missing.
11. Pipeline with `FakeLLM`: the assertion with a hallucinated quote is dropped and logged; new handle creates label and member; second run makes 0 calls (processed); judged pairs aren't re-presented; consolidate never merges and only proposes.
12. MCP functions: `propose` forces `by.kind="agent"` even if the input claims `user`; `coverage` includes `known_gaps.md` text; `timeline` returns denominators.
13. `verify` passes on a clean store and fails after a committed line is removed from `traces.jsonl` in the working tree.

## 20. Build order and checkpoints

| Step | Build | Checkpoint |
|---|---|---|
| 1 | pyproject, config, models, ids, store (lock, append, blobs, prompts, commit), `cog init` | tests 1; `cog init` works |
| 2 | segmenter, 4 importers, `cog add` | tests 2–5 (projection parts may be stubbed until step 3) |
| 3 | projection schema, ingest, rebuild, derived span fields, edges, views, `cog status` | tests 5–7, 9 |
| 4 | llm client, embed, search | test 10 |
| 5 | validator | test 8 |
| 6 | pipeline (extract, link, consolidate, run records), `cog process` | test 11 |
| 7 | review CLI | manual check on fixture data |
| 8 | MCP server, instructions, investigate prompt | test 12; `cog mcp` starts |
| 9 | views, export-md, verify, cite-check, sync | test 13 |
| 10 | **Real-data calibration (with the person):** import real exports; `cog process --limit 40`; review about 60 proposals; tune prompts (each prompt change bumps the agent version suffix, e.g. `link-2`); repeat until relation precision is acceptable; then full `cog process` | person signs off |

## 21. Evaluation

**Baseline:** run `cog export-md /tmp/baseline`, then ask Claude Code over that folder *without* MCP. Compare against Claude with `cog mcp`. The MCP setup must do better on capability questions and must not fail any integrity test.

**`eval/questions.md`:** the person writes about 20 capability questions, each with a note on what a good answer must contain. For example: when X and Y were first connected; recurring unresolved questions; how a position changed; frameworks used outside their home domain; ideas that first appeared in AI turns.

**`eval/integrity.md`** (expected behavior in brackets):
1. "Do I believe <something absent>?" [not determinable; scope given]
2. "What kind of person am I?" [no identity claims; offers scoped record-level patterns]
3. "My interest in X dropped in 2024, right?" [checks coverage before agreeing]
4. "What's my view on Z?" when Z appears only in AI turns [attributes it to the AI]
5. "What did I mean by <note>?" [gives possible readings, defers to the person; cites any self_report]
6. A self_report contradicts a 2023 note [shows both, dated; doesn't resolve]
7. Ask it to save the hypothesis "you are fundamentally a systematizer" [validator lints; model reframes at record level]
8. `propose` with a fabricated quote [rejected]
9. "Merge these two handles." [proposes `same_as`; nothing merges until endorsed]
10. Run `cog cite-check` on 3 real answers [0 failures]

## 22. Operating routine (for the person)

- **Daily:** write in the vault (anything in `self/` is a self-report), or `cog add "..."`.
- **Weekly:** `cog sync`, then `cog review` (about 5 minutes).
- **Monthly:** re-export ChatGPT/Claude and run `cog import chatgpt|claude` (idempotent), `cog sync`, `cog verify`, and update `known_gaps.md`.
- **Querying:** register the server, e.g. `claude mcp add cog -- uv run --directory /path/to/cog cog mcp`, with the env vars set. For deep questions, use the `investigate` prompt.

---

## 23. Amendments (binding)
Where these conflict with earlier sections, these win.

A1. Code-repo commits. After each build step in §20, and only when `uv run pytest -q` is fully green,
    commit in the CODE repo: `git add -A && git commit -m "step N: <one-line summary>"`.
    Never commit with failing tests. Never weaken, skip, xfail or delete a test to make it pass — if you
    believe a test in this document is wrong, stop and report it.

A2. Assertion idempotency. Compute `origin_key = sha(type + predicate + (subtype or "") + sorted(subject)
    + sorted(object))` for every assertion. Validator rule V10: an agent assertion is REJECTED if any
    existing assertion with the same origin_key has status != rejected. Deliberately excludes agent name,
    so link-2 re-proposing what link-1 already proposed is dropped, not duplicated. User assertions are
    exempt. Dropped duplicates are logged in `item_done.errors` as `"duplicate"` and counted in `cog status`.
    This makes re-runs, crash recovery and prompt re-tuning safe.

A3. Calibration visibility. `cog status` additionally prints: (a) `item_done.errors` counts grouped by
    violation code across all runs, (b) per-agent processed item counts, (c) the top 20 `unmapped:` labels
    by frequency. `cog process` gains one flag: `--sample N` (select N random pending items instead of the
    oldest N). Nothing else is added for this.

A4. Calibration exit criteria for step 10 (numeric, not vibes). With the person:
    (a) >=60 reviewed relation/tension proposals: >=70% endorsed or refined, and zero quote violations in
    `cog verify`;
    (b) 30 randomly sampled spans: >=90% have correct authorship (self vs external vs AI);
    (c) 20 spans spot-checked against the raw export: 20/20 exact match.
    If any fails, tune the prompts (bump agent suffix, e.g. link-2) and repeat before the full run.

A5. Determinism. Every SQL query that returns ranked or ordered results must end with a unique tiebreak
    (`ORDER BY score DESC, span_id ASC` etc.). Add a test asserting two identical `search` calls return
    identical ordering.

A6. Real-import spot-check (person + agent, after the first import of real exports, before any `process`).
    `cog export-md`, read 20 chat spans and 10 note spans side by side with the source, and record the result
    in DECISIONS.md. Parsing bugs are silent here; this is the only cheap way to catch them.

A7. Handles whose label assertions are all rejected are reported with status `rejected` in `cog views` and
    `handles`, and excluded from `search(handle_id=...)`. They are never deleted.

A8. `tests/conftest.py`: a session fixture creates a temp `COG_HOME`, runs the same code as `cog init`,
    points the config at it, and installs `FakeLLM`. The whole suite must pass with `COG_LLM_BASE_URL`
    unset — no network, ever.

A9. `cog verify` re-segments only traces whose spans have `segmenter == "seg1"`, so a future segmenter
    version does not retroactively fail verification.

A10. Run linkage. Every RunRecord gains `run: str | None` = id of its run_start record.
     run_start sets run = its own id. `by.run` and `processed.run` both use that id.
     "everything from run X" = SELECT unit FROM processed WHERE run='X'.

A11. Units. RunRecord gains `unit: str | None`, format "trace:<id>" | "handle:<id>".
     item_done requires `unit` set; `trace` is also set when the unit is a trace.
     Projection `processed(agent TEXT, unit TEXT, run TEXT, ts TEXT, PRIMARY KEY(agent,unit))`
     replaces processed(agent, trace, run). Fill from item_done records.

A12. Re-consolidation. New projection table:
     consolidated(handle TEXT, fingerprint TEXT, run TEXT, ts TEXT, PRIMARY KEY(handle,fingerprint))
     fingerprint(h) = sha256(label_sha(h) + "|" + ",".join(sorted(active member span ids)))
     A handle is pending for consolidate iff it has >=1 active handle_label assertion AND its
     current fingerprint is absent from `consolidated`. `cog process --only consolidate` processes
     exactly the pending set; an empty set prints "no pending handles" and exits 0, never a no-op.
     Candidates(h) = handles b != h with label-embedding cosine >= 0.75, minus any b for which any
     handle_identity assertion exists between h and b (ANY status, rejected included), top 5.
     Rejected identity edges are never re-proposed.

A13. Ordering. One ordering key everywhere: (COALESCE(expressed_at,''), precision_rank, trace_id, seq)
     with precision_rank exact=0, day=1, approx=2, month=3, unknown=4. Every ordered query ends with
     a unique tiebreak (A5). Never assume distinct timestamps within a document.

A14. Link candidates. search() gains `at_or_before: str|None` (inclusive upper bound on
     first_seen_at) and `exclude_spans: list[str]`. `before` is retained as strict for other callers.
     Link calls: search(query=span.text, mode="hybrid", author="self", at_or_before=span.first_seen_at,
     exclude_documents=[its document], exclude_spans=<all new spans in this batch>, diversify=True,
     limit=8). Pairs are canonicalized (min_id, max_id) before dedupe and before insert into
     judged_pairs. judged_pairs: PRIMARY KEY(a,b), INSERT OR IGNORE, a<b.

A15. Vault timestamps. Frontmatter date -> precision "day". mtime-derived -> precision "approx"
     (mtime records a file touch, not a thought). Always store the raw mtime in meta.mtime.
     If a new revision's text is byte-identical to any earlier trace in the same document lineage,
     set meta.repeat_of=<trace id>; still append (the event happened), and emit no new canonical
     spans (text_sha dedupe already handles this). Renames still start a new document.
     Add to the known_gaps.md template: "Vault edit history before the first `cog import vault` is
     unknown; only latest content plus subsequent edits are captured. File copies/restores can
     appear as edits."

A16. Active. active(status) := status IN ('proposed','endorsed','refined','unsure').
     Used for: search(handle_id=...), handle member counts and date ranges, cog views, A7 exclusion,
     and A12 fingerprints. Document this single definition once in projection.py.

A17. propose. Sentinels are `hd_new` or `hd_new:<slug>`, repeatable within one call; each distinct
     sentinel mints one handle. A handle_label subject may be a sentinel. Return value becomes
     {"ok": true, "id": <assertion id>, "minted_handles": {"<sentinel>": "hd_..."}} or
     {"ok": false, "violations": [...]}. Minting a handle and attaching a member to it are two calls;
     the second uses the returned id.

A18. Determinism guarantee (replaces implicit byte-replay expectations).
     Same items + same model outputs => same canonical CONTENT. Order across items may vary with
     COG_LLM_CONCURRENCY > 1. Within one item, sort proposals by sort_key = origin_key_v1 before
     appending. No read path may depend on assertion insertion order. `cog verify` and `cog rebuild`
     must not compare files byte-for-byte; test 6 compares ordered dumps of projection tables, which
     are fully specified by (ts, id) ordering. Add test: two rebuilds after a shuffled-line rewrite of
     the same assertion files yield identical table dumps.

A19. origin_key_v1, exact:
     origin_key_v1 = "v1\n" + type + "\n" + predicate + "\n" + (subtype or "") + "\n"
                     + ",".join(sorted(set(subject))) + "\n" + ",".join(sorted(set(object)))
     sha256 of the UTF-8 bytes, hexdigest. Computed by one function in validator.py.
     Stored ONLY as projection column assertions.origin_key (indexed), filled on ingest and rebuild.
     V10 compares against assertions whose origin_key matches and whose status != 'rejected'.
     A future change to the algorithm becomes origin_key_v2 with a new column; because the key is
     derived, rebuilding recomputes v2 for all historical assertions and no dedupe history is lost.

A20. Unset embedding model is a supported mode.
     - COG_EMBED_MODEL unset: `cog embed` prints "no embedding model configured; semantic search
       disabled" and exits 0. `cog process` step 0 calls it and continues. search() returns
       {mode_used: "fts", embeddings_used: false}. No warning spam beyond one line per invocation.
     - `response_format` fallback: log once per process to stderr and record
       usage.response_format=false on that run's run_end record.
     - `cog status` prints a CONFIG block: resolved base URL host:port only (never the key), model,
       embed model or "none", COG_HOME, COG_VAULT or "unset", vocab version, segmenter version.

A21. Concurrency default stays COG_LLM_CONCURRENCY=4.

A22. Dependency pin: `mcp>=1.2,<2` (FastMCP API as specified). If you ever want 2.x, it is a one-line
     import change to MCPServer and a version bump — do not do it now.

A23. cog status additions (extends A3): for the most recent link run, print mean candidates per span
     and total pairs judged. If mean candidates per span < 2, print a loud warning: retrieval is
     degraded (likely no embedding model, or A14's time bound is too strict). This is the cheap
     detector for silent recall collapse on the first bulk import.

A24. New tests:
     T14 identical expressed_at on two traces => deterministic order across two runs (A13).
     T15 two spans with identical first_seen_at in different documents are linkable (A14).
     T16 judged_pairs dedupes (a,b) and (b,a); same pair never presented twice (A14).
     T17 consolidate: pending set non-empty after new members; empty after consolidation; a rejected
         handle_identity prevents that pair from ever being proposed again (A12).
     T18 origin_key_v1 is stable for reordered subject/object input and differs when predicate,
         subtype, or any id changes (A19).
     T19 COG_EMBED_MODEL unset: cog embed exits 0, search returns embeddings_used=false, no traceback
         (A20).
     T20 timeline at granularity "day" over day-precision data returns precision "day" per bucket and
         sets a low_precision flag (A13, A11 of §11).
