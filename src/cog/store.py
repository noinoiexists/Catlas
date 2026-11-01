"""Canonical append-only store (PLAN §7).

No function here rewrites or truncates a canonical file. Append-only is the
whole point: JSONL files under $COG_HOME only ever grow.
"""

from __future__ import annotations

import fcntl
import json
import os
import subprocess
from contextlib import contextmanager
from importlib import resources
from pathlib import Path
from typing import Iterable, Iterator

from . import ids
from .models import Adjudication, Assertion, RunRecord, Span, Trace

KNOWN_GAPS_TEMPLATE = """# Known gaps in the record
Write things the system cannot see. This file is shown to every model that queries COG.
- Chat history before <date> not captured.
- Note revision history before first `cog import vault` is unknown (only latest content captured).
- Vault edit history before the first `cog import vault` is unknown; only latest content plus subsequent edits are captured. File copies/restores can appear as edits.
- Conversations with people, reading without highlights, and thinking never written down are not in the record.
"""

GITIGNORE = "derived/\n.lock\n"

# kind -> reader model, and how to locate the file(s) holding that kind.
_SIMPLE_FILES: dict[str, tuple[str, type]] = {
    "traces": ("traces.jsonl", Trace),
    "spans": ("spans.jsonl", Span),
    "runs": ("log/runs.jsonl", RunRecord),
}
_MONTHLY_FILES: dict[str, tuple[str, type]] = {
    "assertions": ("log/assertions", Assertion),
    "adjudications": ("log/adjudications", Adjudication),
}


class StoreError(RuntimeError):
    pass


def package_vocab() -> str:
    return resources.files("cog").joinpath("vocab.yaml").read_text(encoding="utf-8")


def init_home(home: Path) -> None:
    """Create the data-home structure, git repo and initial commit (§18 `cog init`).

    DECISION: idempotent — existing files are left untouched, only missing pieces are created.
    """
    home = Path(home)
    home.mkdir(parents=True, exist_ok=True)
    for sub in ("blobs", "log/assertions", "log/adjudications", "prompts", "derived"):
        (home / sub).mkdir(parents=True, exist_ok=True)
    for rel in ("traces.jsonl", "spans.jsonl", "log/runs.jsonl"):
        (home / rel).touch(exist_ok=True)
    vocab = home / "vocab.yaml"
    if not vocab.exists():
        vocab.write_text(package_vocab(), encoding="utf-8")
    gaps = home / "known_gaps.md"
    if not gaps.exists():
        gaps.write_text(KNOWN_GAPS_TEMPLATE, encoding="utf-8")
    gitignore = home / ".gitignore"
    if not gitignore.exists():
        gitignore.write_text(GITIGNORE, encoding="utf-8")
    if not (home / ".git").exists():
        _git(home, "init", "-q")
    store = Store(home)
    store.commit("cog init")


def _git(home: Path, *args: str) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *args], cwd=home, capture_output=True, text=True)


class Store:
    def __init__(self, home: Path):
        self.home = Path(home)

    # ---- locking -------------------------------------------------------
    @contextmanager
    def lock(self) -> Iterator[None]:
        ll = self.home / ".lock"
        ll.parent.mkdir(parents=True, exist_ok=True)
        with open(ll, "a") as fh:
            fcntl.flock(fh, fcntl.LOCK_EX)
            try:
                yield
            finally:
                fcntl.flock(fh, fcntl.LOCK_UN)

    # ---- paths ---------------------------------------------------------
    def _file_batches(self, kind: str, records: list) -> list[tuple[Path, list]]:
        if kind in _SIMPLE_FILES:
            return [(self.home / _SIMPLE_FILES[kind][0], records)]
        if kind in _MONTHLY_FILES:
            sub = _MONTHLY_FILES[kind][0]
            by_month: dict[str, list] = {}
            for rec in records:
                by_month.setdefault(rec.ts[:7], []).append(rec)
            return [(self.home / sub / f"{m}.jsonl", by_month[m]) for m in sorted(by_month)]
        raise StoreError(f"unknown record kind: {kind}")

    # ---- writes --------------------------------------------------------
    def _append_unlocked(self, kind: str, records: list) -> None:
        for path, batch in self._file_batches(kind, records):
            path.parent.mkdir(parents=True, exist_ok=True)
            # "a" only: canonical files are never opened for writing otherwise.
            with open(path, "a", encoding="utf-8") as fh:
                for rec in batch:
                    fh.write(rec.model_dump_json() + "\n")
                fh.flush()
                os.fsync(fh.fileno())

    def append(self, kind: str, records: Iterable) -> None:
        records = list(records)
        if not records:
            return
        with self.lock():
            self._append_unlocked(kind, records)

    def append_many(self, batches: list[tuple[str, Iterable]]) -> None:
        """Append several kinds under one lock, so an item's records land together."""
        prepared = [(kind, list(records)) for kind, records in batches]
        with self.lock():
            for kind, records in prepared:
                if records:
                    self._append_unlocked(kind, records)

    def put_blob(self, data_or_path, ext: str) -> str:
        data = Path(data_or_path).read_bytes() if isinstance(data_or_path, (str, Path)) else data_or_path
        digest = ids.blob_sha(data)
        dest = self.home / "blobs" / digest[:2] / f"{digest}.{ext.lstrip('.')}"
        with self.lock():
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
        return digest

    def save_prompt(self, text: str) -> str:
        digest = ids.sha(text)
        dest = self.home / "prompts" / f"{digest}.txt"
        with self.lock():
            if not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
        return digest

    # ---- reads ---------------------------------------------------------
    def _read_file(self, path: Path):
        if not path.exists():
            return
        with open(path, encoding="utf-8") as fh:
            for line in fh:
                if line.strip():
                    yield json.loads(line)

    def _iter_kind(self, kind: str):
        if kind in _SIMPLE_FILES:
            rel, model = _SIMPLE_FILES[kind]
            for raw in self._read_file(self.home / rel):
                yield model.model_validate(raw)
            return
        if kind in _MONTHLY_FILES:
            sub, model = _MONTHLY_FILES[kind]
            for path in sorted((self.home / sub).glob("*.jsonl")):
                for raw in self._read_file(path):
                    yield model.model_validate(raw)
            return
        raise StoreError(f"unknown record kind: {kind}")

    def iter_traces(self) -> Iterator[Trace]:
        yield from self._iter_kind("traces")

    def iter_spans(self) -> Iterator[Span]:
        yield from self._iter_kind("spans")

    def iter_assertions(self) -> Iterator[Assertion]:
        yield from self._iter_kind("assertions")

    def iter_adjudications(self) -> Iterator[Adjudication]:
        yield from self._iter_kind("adjudications")

    def iter_runs(self) -> Iterator[RunRecord]:
        yield from self._iter_kind("runs")

    def blob_path(self, digest: str) -> Path | None:
        for path in (self.home / "blobs").glob(f"{digest[:2]}/{digest}.*"):
            return path
        return None

    # ---- git -----------------------------------------------------------
    def commit(self, message: str) -> None:
        """git add -A and commit inside $COG_HOME; a no-op when nothing changed."""
        if not (self.home / ".git").exists():
            return
        add = _git(self.home, "add", "-A")
        if add.returncode != 0:
            raise StoreError(add.stderr.strip() or "git add failed")
        staged = _git(self.home, "diff", "--cached", "--quiet")
        if staged.returncode == 0:
            return
        commit = _git(self.home, "commit", "-q", "-m", message)
        if commit.returncode != 0:
            raise StoreError(commit.stderr.strip() or "git commit failed")
