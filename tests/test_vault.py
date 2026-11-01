"""Test 5 (import half): vault ignores _generated, self/ is a self-report,
edits make one revision, unchanged files add nothing."""

import shutil
import sqlite3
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
    assert latest.expressed_at_precision == "approx"  # A15: mtime is a touch, not a thought
    assert "mtime" in latest.meta
    assert "A new paragraph." in latest.text


def test_links_to_edge(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    edges = conn.execute(
        "SELECT src, dst FROM edges WHERE kind='links_to' ORDER BY src, dst"
    ).fetchall()
    conn.close()
    assert ("vault:a.md", "vault:b.md") in edges


def test_projection_after_edit_deletes_a_paragraph(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    path = vault / "a.md"
    path.write_text(path.read_text().replace("Some paragraph about memory.\n\n", ""))
    import_vault(Store(fresh_home), vault)

    conn = sqlite3.connect(fresh_home / "derived" / "index.sqlite")
    deleted = conn.execute(
        'SELECT id, canonical_id, is_canonical, in_current, first_seen_at FROM spans'
        " WHERE text LIKE '%Some paragraph about memory.%'"
    ).fetchall()
    assert len(deleted) == 1
    sid, canonical_id, is_canonical, in_current, first_seen_at = deleted[0]
    assert canonical_id == sid
    assert is_canonical == 1
    assert in_current == 0  # text no longer in the latest revision
    assert first_seen_at == "2023-05-01T00:00:00Z"

    quotes = conn.execute(
        "SELECT id, trace, is_canonical, in_current FROM spans WHERE text LIKE '> A quoted%'"
        " ORDER BY trace"
    ).fetchall()
    conn.close()
    assert len(quotes) == 2  # unchanged blockquote in both revisions
    canonical = [q for q in quotes if q[2] == 1]
    assert len(canonical) == 1
    assert all(q[3] == 1 for q in quotes)
    assert canonical[0] == quotes[0]  # the earliest revision's copy is canonical


def test_reverting_text_marks_repeat_of(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    original = {t.document: t for t in Store(fresh_home).iter_traces()}["vault:a.md"]
    path = vault / "a.md"
    original_text = path.read_text()

    path.write_text(original_text + "\nA change.\n")
    import_vault(Store(fresh_home), vault)
    path.write_text(original_text)
    import_vault(Store(fresh_home), vault)

    revisions = [t for t in Store(fresh_home).iter_traces() if t.document == "vault:a.md"]
    assert len(revisions) == 3
    assert revisions[-1].meta.get("repeat_of") == original.id
    assert revisions[-1].meta.get("mtime") is not None


def test_self_report_and_note_spans(fresh_home, tmp_path):
    vault = _vault(tmp_path)
    import_vault(Store(fresh_home), vault)
    spans = list(Store(fresh_home).iter_spans())
    assert any(s.author == "external_human" for s in spans)  # the > block in a.md
    traces = {t.id: t for t in Store(fresh_home).iter_traces()}
    for span in spans:
        assert traces[span.trace].text[span.start : span.end] == span.text
