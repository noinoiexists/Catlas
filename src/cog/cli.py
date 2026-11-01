"""CLI entry point (PLAN §18). Steps 1–2: init, imports, add."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal

import typer

from . import config as config_mod
from . import embed as embed_mod
from . import mcp_server
from . import projection
from . import review as review_mod
from .pipeline import run as pipeline
from .importers import chatgpt as chatgpt_importer
from .importers import claude as claude_importer
from .importers import text as text_importer
from .importers import vault as vault_importer
from .store import Store, init_home

app = typer.Typer(no_args_is_help=True, add_completion=False)
import_app = typer.Typer(no_args_is_help=True)
app.add_typer(import_app, name="import")


@app.callback()
def main() -> None:
    config_mod.check_fts5()


def _store() -> Store:
    return Store(config_mod.load().home)


def _report(label: str, counts: dict) -> None:
    typer.echo(f"{label}: {counts}")


@app.command("init")
def init() -> None:
    """Create $COG_HOME structure, vocab, known_gaps, git repo and initial commit."""
    cfg = config_mod.load()
    init_home(cfg.home)
    typer.echo(f"Initialized COG home at {cfg.home}")


@import_app.command("chatgpt")
def import_chatgpt(path: Annotated[Path, typer.Argument(exists=True)]) -> None:
    """Import a ChatGPT export (.zip or conversations.json)."""
    _report("chatgpt", chatgpt_importer.import_chatgpt(_store(), path))


@import_app.command("claude")
def import_claude(path: Annotated[Path, typer.Argument(exists=True)]) -> None:
    """Import a Claude export (.zip or conversations.json)."""
    _report("claude", claude_importer.import_claude(_store(), path))


@import_app.command("vault")
def import_vault() -> None:
    """Import the Obsidian vault at $COG_VAULT."""
    cfg = config_mod.load()
    if cfg.vault is None:
        typer.echo("COG_VAULT is not set.", err=True)
        raise typer.Exit(1)
    _report("vault", vault_importer.import_vault(_store(), cfg.vault))


@import_app.command("text")
def import_text(
    path: Annotated[Path, typer.Argument(exists=True)],
    channel: Annotated[str, typer.Option("--channel")],
    title: Annotated[str | None, typer.Option("--title")] = None,
    date: Annotated[str | None, typer.Option("--date")] = None,
    author: Annotated[Literal["self", "external_human"], typer.Option("--author")] = "self",
    refers_to: Annotated[str | None, typer.Option("--refers-to")] = None,
) -> None:
    """Import a plain-text document as one trace."""
    _report(
        "text",
        text_importer.import_text(
            _store(),
            path,
            channel=channel,
            title=title,
            date=date,
            author=author,
            refers_to=refers_to,
        ),
    )


@app.command("rebuild")
def rebuild() -> None:
    """Delete derived/index.sqlite and rebuild it from canonical data."""
    store = _store()
    typer.echo(f"rebuild: {projection.rebuild(store)}")
    store.commit("cog rebuild")


@app.command("embed")
def embed_cmd() -> None:
    """Embed every canonical span and handle label that is missing."""
    store = _store()
    typer.echo(f"embed: {embed_mod.embed_missing(store)}")
    store.commit("cog embed")


@app.command("status")
def status() -> None:
    """Counts: traces, spans, handles, assertions, processing and embedding coverage."""
    report = projection.status_report(_store())
    for row in report["traces_by_channel_role"]:
        typer.echo(f"traces {row['channel']} {row['role']}: {row['traces']}")
    typer.echo(f"spans: {report['spans']}")
    typer.echo(f"handles: {report['handles']}")
    for row in report["assertions_by_type_status"]:
        typer.echo(f"assertions {row['type']} {row['status']}: {row['n']}")
    for agent in sorted(report["unprocessed"]):
        typer.echo(
            f"processed {agent}: {report['processed_by_agent'].get(agent, 0)}"
            f" unprocessed: {report['unprocessed'][agent]}"
        )
    typer.echo(f"unembedded canonical spans: {report['unembedded']}")
    for code, n in report["errors_by_code"].items():
        typer.echo(f"item_done errors {code}: {n}")
    for row in report["unmapped_top"]:
        typer.echo(f"unmapped {row['label']}: {row['n']}")


@app.command("process")
def process(
    limit: Annotated[int | None, typer.Option("--limit")] = None,
    only: Annotated[str | None, typer.Option("--only")] = None,
    yes: Annotated[bool, typer.Option("--yes")] = False,
    sample: Annotated[int | None, typer.Option("--sample")] = None,
) -> None:
    """Run extract, link and consolidate over pending traces."""
    if only not in (None, "extract", "link", "consolidate"):
        typer.echo("--only must be extract, link or consolidate.", err=True)
        raise typer.Exit(1)
    store = _store()
    planned = pipeline.plan(store, only, limit, sample)
    typer.echo(
        f"planned LLM calls: extract {planned['extract_calls']}, "
        f"link {planned['link_calls']}, consolidate <= {planned['consolidate_calls']} "
        f"(total <= {planned['total_calls']})"
    )
    if not yes:
        typer.confirm("Proceed?", abort=True)
    typer.echo(f"process: {pipeline.run_pipeline(store, only, limit, sample)}")
    store.commit("cog process")


@app.command("mcp")
def mcp() -> None:
    """Start the MCP stdio server."""
    mcp_server.run()


@app.command("review")
def review(
    n: Annotated[int, typer.Option("--n")] = 20,
    type_filter: Annotated[str, typer.Option("--type")] = "all",
) -> None:
    """Review proposed assertions: endorse, reject, refine, unsure, skip."""
    if type_filter not in review_mod.TYPE_FILTERS:
        typer.echo(f"--type must be one of: {', '.join(review_mod.TYPE_FILTERS)}", err=True)
        raise typer.Exit(1)
    review_mod.run_review(_store(), n=n, type_filter=type_filter)


@app.command("add")
def add(
    text: Annotated[str, typer.Argument()],
    self_report: Annotated[bool, typer.Option("--self-report")] = False,
    refers_to: Annotated[str | None, typer.Option("--refers-to")] = None,
) -> None:
    """Add a CLI fragment, or a dated self-report with --self-report."""
    _report("add", text_importer.add_fragment(_store(), text, self_report, refers_to))
