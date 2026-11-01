"""Canonical record formats (PLAN §5). Every model forbids extra fields."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict

Role = Literal["self", "ai_assistant", "external_human", "unknown"]
Precision = Literal["exact", "day", "month", "approx", "unknown"]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Trace(_Strict):
    id: str
    kind: Literal["chat_message", "note_revision", "fragment", "self_report", "document"]
    channel: str
    document: str
    document_title: str | None = None
    locator: str
    parent: str | None = None
    role: Role
    on_main_path: bool = True
    expressed_at: str | None = None
    expressed_at_precision: Precision
    refers_to_time: str | None = None
    recorded_at: str
    capture_mode: Literal["deliberate", "bulk_import"]
    source_blob: str | None = None
    text: str
    meta: dict = {}


class Span(_Strict):
    id: str
    trace: str
    document: str
    seq: int
    start: int
    end: int
    text: str
    author: Role
    text_sha: str
    segmenter: Literal["seg1"] = "seg1"


class AgentRef(_Strict):
    kind: Literal["agent", "user"]
    agent: str | None = None
    model: str | None = None
    prompt_sha: str | None = None
    run: str | None = None


class Evidence(_Strict):
    span: str
    quote: str


class Scope(_Strict):
    time_range: tuple[str, str]
    channels: list[str]


class CounterEvidence(_Strict):
    queries: list[str]
    spans: list[Evidence] = []
    summary: str


class Assertion(_Strict):
    id: str
    ts: str
    by: AgentRef
    level: Literal["record", "world"]
    type: Literal[
        "unit",
        "relation",
        "handle_label",
        "handle_member",
        "handle_identity",
        "authorship",
        "hypothesis",
        "challenge",
    ]
    predicate: str
    subtype: str | None = None
    subject: list[str]
    object: list[str] = []
    grade: Literal["explicit", "inferred"] = "inferred"
    evidence: list[Evidence] = []
    gloss: str | None = None
    label: str | None = None
    confidence: float | None = None
    scope: Scope | None = None
    counter_evidence: CounterEvidence | None = None
    supersedes: str | None = None
    vocab_version: str
    lint: list[str] = []


class Adjudication(_Strict):
    id: str
    ts: str
    target: str
    verdict: Literal["endorse", "reject", "refine", "unsure"]
    note: str | None = None
    replacement: str | None = None


class RunRecord(_Strict):
    id: str
    ts: str
    event: Literal["run_start", "item_done", "run_end"]
    agent: str
    model: str | None = None
    prompt_sha: str | None = None
    run: str | None = None  # A10: id of this run's run_start record
    unit: str | None = None  # A11: "trace:<id>" | "handle:<id>"
    trace: str | None = None
    judged_pairs: list[tuple[str, str]] = []
    errors: list[str] = []
    usage: dict = {}
