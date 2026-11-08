"""CLI entry point (PLAN §18). Steps 1–2: init, imports, add."""

from __future__ import annotations

from pathlib import Path
from typing import Annotated, Literal
from urllib.parse import urlparse

import typer

from . import config as config_mod
from . import embed as embed_mod
from . import validator
from . import exporting, mcp_server, projection, views as views_mod
from . import review as review_mod
from . import verify as verify_mod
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
    if config_mod.load().embed_model is None:
        # A20: FTS-only is a supported mode.
        typer.echo("no embedding model configured; semantic search disabled")
        return
    store = _store()
    typer.echo(f"embed: {embed_mod.embed_missing(store)}")
    store.commit("cog embed")


@app.command("status")
def status() -> None:
    """Counts: traces, spans, handles, assertions, processing and embedding coverage."""
    cfg = config_mod.load()
    store = _store()
    report = projection.status_report(store)
    vocab = validator.load_vocab(store.home)
    base = urlparse(cfg.llm_base_url).netloc if cfg.llm_base_url else "unset"
    typer.echo("CONFIG")
    typer.echo(f"  llm base url: {base}")  # host:port only, never the key
    typer.echo(f"  model: {cfg.llm_model or 'none'}")
    typer.echo(f"  embed model: {cfg.embed_model or 'none'}")
    typer.echo(f"  COG_HOME: {cfg.home}")
    typer.echo(f"  COG_VAULT: {cfg.vault or 'unset'}")
    typer.echo(f"  vocab version: {vocab.get('version', 'unknown')}")
    typer.echo("  segmenter: seg1")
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
    typer.echo(f"pending consolidation handles: {report['pending_consolidation']}")
    typer.echo(f"unembedded canonical spans: {report['unembedded']}")
    for code, n in report["errors_by_code"].items():
        typer.echo(f"item_done errors {code}: {n}")
    for row in report["unmapped_top"]:
        typer.echo(f"unmapped {row['label']}: {row['n']}")
    metrics = report["link_metrics"]
    if metrics["run"]:
        typer.echo(
            f"link run {metrics['run']}: mean candidates per span "
            f"{metrics['mean_candidates_per_span']:.2f}, pairs judged {metrics['pairs_judged']}"
        )
        if metrics["degraded"]:
            typer.echo(
                "WARNING: retrieval is degraded (mean candidates per span < 2; likely no "
                "embedding model, or the A14 time bound is too strict)",
                err=True,
            )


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
    cfg = config_mod.load()
    if only == "consolidate" and not cfg.embed_model:
        typer.echo("no embedding model configured; consolidation disabled")
        return
    store = _store()
    planned = pipeline.plan(store, only, limit, sample)
    if only == "consolidate" and not planned["pending_handles"]:
        typer.echo("no pending handles")
        return
    if not cfg.embed_model and only in (None, "consolidate"):
        typer.echo("no embedding model configured; semantic search and consolidation disabled")
    if not cfg.llm_model and planned["total_calls"] > 0:
        typer.echo("COG_LLM_MODEL is not set.", err=True)
        raise typer.Exit(1)
    typer.echo(
        f"planned LLM calls: extract {planned['extract_calls']}, "
        f"link {planned['link_calls']}, consolidate <= {planned['consolidate_calls']} "
        f"(total <= {planned['total_calls']})"
    )
    if not yes:
        typer.confirm("Proceed?", abort=True)
    typer.echo(f"process: {pipeline.run_pipeline(store, only, limit, sample, planned=planned)}")
    store.commit("cog process")


@app.command("views")
def views() -> None:
    """Regenerate $COG_VAULT/_generated/ (skipped if COG_VAULT is unset)."""
    cfg = config_mod.load()
    if cfg.vault is None:
        typer.echo("COG_VAULT is not set; skipped.")
        return
    store = _store()
    typer.echo(f"views: {views_mod.generate_views(store, cfg.vault)}")
    store.commit("cog views")


@app.command("export-md")
def export_md(out_dir: Annotated[Path, typer.Argument()]) -> None:
    """Export one Markdown file per document."""
    typer.echo(f"export: {exporting.export_md(_store(), out_dir)}")


@app.command("verify")
def verify() -> None:
    """Check canonical integrity and report failures."""
    report = verify_mod.verify(_store())
    for error in report["errors"]:
        typer.echo(error, err=True)
    typer.echo(f"verify: {'ok' if report['ok'] else 'FAILED'} {report['counts']}")
    if not report["ok"]:
        raise typer.Exit(1)


@app.command("cite-check")
def cite_check(path: Annotated[Path, typer.Argument(exists=True)]) -> None:
    """Check [sp_...] citations and quoted citations in a Markdown answer."""
    report = verify_mod.cite_check(path.read_text(encoding="utf-8"), _store())
    typer.echo(
        f"cite-check: {'ok' if report['ok'] else 'FAILED'} "
        f"verified_quotes={report['verified_quotes']} "
        f"missing={report['missing_spans']} bad_quotes={report['bad_quotes']}"
    )
    if not report["ok"]:
        raise typer.Exit(1)


@app.command("sync")
def sync(yes: Annotated[bool, typer.Option("--yes")] = False) -> None:
    """import vault (if set), embed, process, views."""
    cfg = config_mod.load()
    store = _store()
    if cfg.vault is not None:
        typer.echo(f"vault: {vault_importer.import_vault(store, cfg.vault)}")
    typer.echo(f"embed: {embed_mod.embed_missing(store)}")
    planned = pipeline.plan(store)
    typer.echo(
        f"planned LLM calls: extract {planned['extract_calls']}, "
        f"link {planned['link_calls']}, consolidate <= {planned['consolidate_calls']} "
        f"(total <= {planned['total_calls']})"
    )
    if not yes:
        typer.confirm("Proceed?", abort=True)
    typer.echo(f"process: {pipeline.run_pipeline(store, planned=planned)}")
    if cfg.vault is not None:
        typer.echo(f"views: {views_mod.generate_views(store, cfg.vault)}")
    store.commit("cog sync")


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
