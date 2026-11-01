"""Test 5 (import half): vault ignores _generated, self/ is a self-report,
edits make one revision, unchanged files add nothing."""

import shutil
from pathlib import Path

from cog.importers.vault import import_vault
from cog.store import Store

FIXTURE = Path(__file__).parent / "fixtures" / "vault"


def _vault(tmp_path) -> Path:
    dest = tmp_path / "vault"
    shutil.copytree(FIXTURE, dest)
    return dest


def test_vault_import(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    counts = import_vault(Store(fresh_home), vault)
    assert counts["new"] == 3
    docs = {t.document: t for t in Store(fresh_home).iter_traces()}
    assert set(docs) == {"vault:a.md", "vault:b.md", "vault:self/now.md"}
    assert "vault:_generated/x.md" not in docs

    assert docs["vault:self/now.md"].kind == "self_report"
    assert docs["vault:a.md"].kind == "note_revision"
    assert docs["vault:a.md"].role == "self"
    assert docs["vault:a.md"].capture_mode == "deliberate"
    assert docs["vault:a.md"].document_title == "a"

    assert docs["vault:a.md"].expressed_at == "2023-05-01T00:00:00Z"
    assert docs["vault:a.md"].expressed_at_precision == "day"
    # b.md has no frontmatter date: mtime, approx, backfill flag
    assert docs["vault:b.md"].expressed_at_precision == "approx"
    assert docs["vault:b.md"].meta.get("initial_backfill") is True


def test_unchanged_files_add_nothing(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    counts = import_vault(Store(fresh_home), vault)
    assert counts["new"] == 0
    assert counts["unchanged"] == 3
    assert len(list(Store(fresh_home).iter_traces())) == 3


def test_edit_adds_one_revision_with_correct_parent(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    original = {t.document: t for t in Store(fresh_home).iter_traces()}["vault:a.md"]

    with open(vault / "a.md", "a", encoding="utf-8") as fh:
        fh.write("\nA new paragraph.\n")

    counts = import_vault(Store(fresh_home), vault)
    assert counts["new"] == 1
    revisions = [t for t in Store(fresh_home).iter_traces() if t.document == "vault:a.md"]
    assert len(revisions) == 2
    latest = revisions[-1]
    assert latest.parent == original.id
    assert latest.expressed_at_precision == "exact"
    assert "A new paragraph." in latest.text


def test_self_report_and_note_spans(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    spans = list(Store(fresh_home).iter_spans())
    assert any(s.author == "external_human" for s in spans)  # the > block in a.md
    traces = {t.id: t for t in Store(fresh_home).iter_traces()}
    for span in spans:
        assert traces[span.trace].text[span.start : span.end] == span.text
