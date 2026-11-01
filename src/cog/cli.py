"""CLI entry point (PLAN §18). Step 1 exposes `cog init` only."""

from __future__ import annotations

import typer

from . import config as config_mod
from .store import init_home

app = typer.Typer(no_args_is_help=True, add_completion=False)


@app.callback()
def main() -> None:
    config_mod.check_fts5()


@app.command("init")
def init() -> None:
    """Create $COG_HOME structure, vocab, known_gaps, git repo and initial commit."""
    cfg = config_mod.load()
    init_home(cfg.home)
    typer.echo(f"Initialized COG home at {cfg.home}")
