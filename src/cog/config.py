"""Environment-only configuration (PLAN §3)."""

from __future__ import annotations

import os
import sqlite3
from dataclasses import dataclass
from pathlib import Path


class ConfigError(RuntimeError):
    pass


@dataclass(frozen=True)
class Config:
    home: Path
    vault: Path | None
    llm_base_url: str | None
    llm_api_key: str | None
    llm_model: str | None
    embed_model: str | None
    llm_concurrency: int


def load() -> Config:
    # DECISION: env is read at call time (not import time) so tests can repoint COG_HOME.
    raw_home = os.environ.get("COG_HOME")
    if not raw_home:
        raise ConfigError("COG_HOME is not set. Set it to the data-home directory and retry.")
    vault = os.environ.get("COG_VAULT")
    try:
        concurrency = int(os.environ.get("COG_LLM_CONCURRENCY") or "4")
    except ValueError as exc:
        raise ConfigError("COG_LLM_CONCURRENCY must be an integer.") from exc
    return Config(
        home=Path(raw_home).expanduser(),
        vault=Path(vault).expanduser() if vault else None,
        llm_base_url=os.environ.get("COG_LLM_BASE_URL"),
        llm_api_key=os.environ.get("COG_LLM_API_KEY"),
        llm_model=os.environ.get("COG_LLM_MODEL"),
        embed_model=os.environ.get("COG_EMBED_MODEL"),
        llm_concurrency=concurrency,
    )


def check_fts5() -> None:
    """Fail with a clear message if this SQLite lacks FTS5."""
    try:
        conn = sqlite3.connect(":memory:")
        try:
            conn.execute("CREATE VIRTUAL TABLE temp.t USING fts5(x)")
        finally:
            conn.close()
    except sqlite3.OperationalError as exc:
        raise ConfigError(
            "This SQLite build does not support FTS5, which COG requires. "
            "Install a SQLite/Python build compiled with FTS5."
        ) from exc
