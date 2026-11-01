# Rules for this repo
- PLAN.md is the spec. Build in the order of PLAN.md §20; run `uv run pytest -q` after each step.
- Do not add features, dependencies, config, or abstractions not in PLAN.md. Ambiguity → simplest option,
  `# DECISION:` comment, one line in DECISIONS.md.
- Invariants in PLAN.md §1 are non-negotiable. Never write code that rewrites or truncates canonical
  files under $COG_HOME. Never let machine output enter a trace. Never let MCP create traces,
  self-reports or adjudications.
- Never call a real LLM in tests; use FakeLLM.
- Prompts in pipeline/prompts.py are copied verbatim from PLAN.md §13.
- Do not modify PLAN.md yourself.
