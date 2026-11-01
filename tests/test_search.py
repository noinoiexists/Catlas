"""Test 10 (+ A5): search author/current filters, random determinism, diversify,
FTS fallback and identical ordering across identical calls."""

import shutil
from pathlib import Path

from cog import embed as embed_mod
from cog.importers.chatgpt import import_chatgpt
from cog.importers.claude import import_claude
from cog.importers.vault import import_vault
from cog.search import search
from cog.store import Store

FIXTURES = Path(__file__).parent / "fixtures"


def setup_corpus(fresh_home, tmp_path, delete_paragraph=True):
    import_chatgpt(Store(fresh_home), FIXTURES / "chatgpt" / "conversations.json")
    import_claude(Store(fresh_home), FIXTURES / "claude" / "conversations.json")
    vault = tmp_path / "vault"
    shutil.copytree(FIXTURES / "vault", vault)
    import_vault(Store(fresh_home), vault)
    if delete_paragraph:
        path = vault / "a.md"
        path.write_text(path.read_text().replace("Some paragraph about memory.\n\n", ""))
        import_vault(Store(fresh_home), vault)
    return vault


def test_default_excludes_ai_text(fresh_home, tmp_path):
    setup_corpus(fresh_home, tmp_path, delete_paragraph=False)
    assert search(query="uncertainty")["results"] == []
    with_ai = search(query="uncertainty", author="any")
    assert with_ai["results"]
    assert any(r["author"] == "ai_assistant" for r in with_ai["results"])
    only_self = search(query="entropy")["results"]
    assert only_self
    assert all(r["author"] == "self" for r in only_self)


def test_include_noncurrent_finds_deleted_text(fresh_home, tmp_path):
    setup_corpus(fresh_home, tmp_path, delete_paragraph=True)
    assert search(query="memory")["results"] == []
    res = search(query="memory", include_noncurrent=True)
    assert any("Some paragraph about memory." in r["text"] for r in res["results"])


def test_random_same_seed_is_identical(fresh_home, tmp_path):
    setup_corpus(fresh_home, tmp_path)
    first = [r["span_id"] for r in search(mode="random", seed=7, limit=10)["results"]]
    second = [r["span_id"] for r in search(mode="random", seed=7, limit=10)["results"]]
    assert first == second
    assert first


def test_diversify_caps_results_per_document(fresh_home, tmp_path):
    vault = tmp_path / "quartz-vault"
    vault.mkdir()
    paragraphs = [
        f"Quartz note paragraph number {i}. " + "filler word " * 35 for i in range(6)
    ]
    (vault / "quartz.md").write_text("# Quartz\n\n" + "\n\n".join(paragraphs) + "\n")
    import_vault(Store(fresh_home), vault)

    capped = search(query="quartz", limit=20, diversify=True)["results"]
    uncapped = search(query="quartz", limit=20, diversify=False)["results"]
    assert len(uncapped) == 6
    assert 0 < len(capped) <= 3
    assert len({r["document"] for r in capped}) == 1


def test_hybrid_falls_back_to_fts_without_embeddings(fresh_home, tmp_path):
    setup_corpus(fresh_home, tmp_path, delete_paragraph=False)
    res = search(query="attention")
    assert res["scope"]["embeddings_used"] is False
    assert res["scope"]["mode_used"] == "fts"
    assert res["results"]
    assert res["scope"]["note"].startswith("Results cover only captured traces.")


def test_hybrid_uses_embeddings_when_present(fresh_home, tmp_path, fake_llm):
    setup_corpus(fresh_home, tmp_path, delete_paragraph=False)
    counts = embed_mod.embed_missing(Store(fresh_home), fake_llm)
    assert counts["spans"] > 0
    res = search(query="sleep")
    assert res["scope"]["embeddings_used"] is True
    assert res["results"]


def test_identical_search_calls_have_identical_order(fresh_home, tmp_path, fake_llm):
    setup_corpus(fresh_home, tmp_path, delete_paragraph=False)
    embed_mod.embed_missing(Store(fresh_home), fake_llm)
    first = [r["span_id"] for r in search(query="sleep", mode="hybrid")["results"]]
    second = [r["span_id"] for r in search(query="sleep", mode="hybrid")["results"]]
    assert first == second
