"""Test 13: verify passes on a clean store and fails after a committed line is
removed from traces.jsonl in the working tree."""

import shutil
from pathlib import Path

from cog.importers.chatgpt import import_chatgpt
from cog.importers.vault import import_vault
from cog.store import Store
from cog.verify import cite_check, verify

FIXTURES = Path(__file__).parent / "fixtures"


def _setup(fresh_home, tmp_path):
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES / "vault", vault)
    store = Store(fresh_home)
    import_vault(store, vault)
    import_chatgpt(store, FIXTURES / "chatgpt" / "conversations.json")
    return store


def test_verify_passes_on_clean_store(fresh_home, tmp_path):
    store = _setup(fresh_home, tmp_path)
    report = verify(store)
    assert report["ok"], report["errors"]
    assert report["counts"]["traces"] > 0
    assert report["counts"]["resegmented_traces"] > 0


def test_verify_fails_after_committed_line_is_removed(fresh_home, tmp_path):
    store = _setup(fresh_home, tmp_path)
    path = fresh_home / "traces.jsonl"
    lines = path.read_text(encoding="utf-8").splitlines()
    path.write_text("\n".join(lines[1:]) + "\n", encoding="utf-8")

    report = verify(store)
    assert report["ok"] is False
    assert any("deleted" in error for error in report["errors"])


def test_cite_check(fresh_home, tmp_path):
    store = _setup(fresh_home, tmp_path)
    span = next(s for s in store.iter_spans() if len(s.text) >= 12)
    quote = span.text[:12]

    good = cite_check(f'"{quote}" [{span.id}]', store)
    assert good["ok"] and good["verified_quotes"] == 1

    bad = cite_check('"a quote that does not exist" [' + span.id + "] [sp_ffffffffffffffff]", store)
    assert bad["ok"] is False
    assert bad["bad_quotes"]
    assert "sp_ffffffffffffffff" in bad["missing_spans"]
