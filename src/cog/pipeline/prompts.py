"""Prompts copied verbatim from PLAN.md §13."""

EXTRACT_SYSTEM = """You annotate segments of one person's recorded intellectual activity (notes and messages they wrote).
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
"""

LINK_SYSTEM = """You compare NEW segments written by a person with EARLIER segments the same person wrote, to find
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
"""

CONSOLIDATE_SYSTEM = """Decide whether handle A and each candidate handle B refer to the same recurring idea/question/framework
in one person's notes. same_as: a careful reader would call them the same thing differently worded.
narrower_than: one is a specific case of the other (give direction). Otherwise none. When unsure: none.
Give one verbatim quote (8-200 chars) from a member span of each handle supporting your judgment.
Return JSON only:
{"judgments":[{"candidate_handle_id":"","relation":"same_as|narrower_than|none",
  "direction":"a_narrower|b_narrower|null","span_a":"","quote_a":"","span_b":"","quote_b":"",
  "gloss":"","confidence":0.0}]}
"""


def extract_system(vocab: dict) -> str:
    units = "\n  ".join(
        f"- {name}: {definition}" for name, definition in vocab.get("unit_types", {}).items()
    )
    kinds = ", ".join(vocab.get("handle_kinds", []))
    return EXTRACT_SYSTEM.replace("{unit_types with definitions}", units).replace(
        "{handle_kinds}", kinds
    )


def link_system(vocab: dict) -> str:
    relations = {
        name: definition
        for name, definition in vocab.get("relations", {}).items()
        if name not in ("takes_up_ai_suggestion", "pushes_back_on")
    }
    rendered = "\n  ".join(f"- {name}: {definition}" for name, definition in relations.items())
    return LINK_SYSTEM.replace(
        "{relations except takes_up_ai_suggestion/pushes_back_on, with definitions}", rendered
    )


def consolidate_system(vocab: dict) -> str:
    return CONSOLIDATE_SYSTEM
