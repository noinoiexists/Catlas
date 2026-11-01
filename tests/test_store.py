"""Store and `cog init` smoke tests (checkpoint for step 1)."""

import subprocess

from cog import ids
from cog.models import Trace
from cog.store import Store


def make_trace(text="hello world", parent=None, locator="m1"):
    return Trace(
        id=ids.trace_id("cli", "cli:1", locator, parent, text),
        kind="fragment",
        channel="cli",
        document="cli:1",
        locator=locator,
        parent=parent,
        role="self",
        expressed_at=ids.utc_now(),
        expressed_at_precision="exact",
        recorded_at=ids.utc_now(),
        capture_mode="deliberate",
        text=text,
    )


def test_init_creates_structure_and_first_commit(fresh_home):
    assert (fresh_home / "vocab.yaml").exists()
    assert (fresh_home / "known_gaps.md").read_text().startswith("# Known gaps")
    assert (fresh_home / ".gitignore").read_text() == "derived/\n.lock\n"
    assert (fresh_home / ".git").is_dir()
    log = subprocess.run(
        ["git", "log", "--oneline"], cwd=fresh_home, capture_output=True, text=True
    )
    assert log.returncode == 0
    assert "cog init" in log.stdout


def test_init_is_idempotent(fresh_home):
    from cog.store import init_home

    before = (fresh_home / "vocab.yaml").read_text()
    init_home(fresh_home)
    assert (fresh_home / "vocab.yaml").read_text() == before


def test_append_and_iterate_traces(fresh_home):
    store = Store(fresh_home)
    t1, t2 = make_trace("one", locator="m1"), make_trace("two", locator="m2")
    store.append("traces", [t1, t2])
    got = list(store.iter_traces())
    assert [t.id for t in got] == [t1.id, t2.id]


def test_append_never_rewrites_existing_lines(fresh_home):
    store = Store(fresh_home)
    store.append("traces", [make_trace("one", locator="m1")])
    path = fresh_home / "traces.jsonl"
    first = path.read_text()
    store.append("traces", [make_trace("two", locator="m2")])
    assert path.read_text().startswith(first)


def test_monthly_assertion_files(fresh_home):
    from cog.models import AgentRef, Assertion

    store = Store(fresh_home)
    a = Assertion(
        id=ids.new_id("as_"),
        ts="2024-03-11T00:00:00Z",
        by=AgentRef(kind="agent", agent="extract-1"),
        level="record",
        type="unit",
        predicate="idea",
        subject=["sp_1"],
        vocab_version="1",
    )
    store.append("assertions", [a])
    assert (fresh_home / "log/assertions/2024-03.jsonl").exists()
    assert [x.id for x in store.iter_assertions()] == [a.id]


def test_put_blob_is_content_addressed_and_idempotent(fresh_home):
    store = Store(fresh_home)
    digest = store.put_blob(b"raw bytes", "json")
    path = fresh_home / "blobs" / digest[:2] / f"{digest}.json"
    assert path.read_bytes() == b"raw bytes"
    mtime = path.stat().st_mtime
    assert store.put_blob(path, "json") == digest
    assert path.stat().st_mtime == mtime


def test_save_prompt(fresh_home):
    store = Store(fresh_home)
    digest = store.save_prompt("system prompt text")
    assert (fresh_home / "prompts" / f"{digest}.txt").read_text() == "system prompt text"


def test_commit_noop_when_nothing_changed(fresh_home):
    store = Store(fresh_home)

    def head():
        return subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=fresh_home, capture_output=True, text=True
        ).stdout

    before = head()
    store.commit("nothing")
    assert head() == before
    store.append("traces", [make_trace()])
    store.commit("add trace")
    assert head() != before
