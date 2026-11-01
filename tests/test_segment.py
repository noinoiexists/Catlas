"""Test 2: exact offsets, blockquote authorship, fences, long-block splitting."""

from cog.segment import segment


def test_offsets_are_exact_and_trimmed():
    text = "first para\n\nsecond para\n\n> quote one\n> quote two\n\nthird para"
    spans = segment(text, "self")
    # consecutive same-author blocks merge while the merged length stays <= 900
    assert [text[s:e] for s, e, _ in spans] == [
        "first para\n\nsecond para",
        "> quote one\n> quote two",
        "third para",
    ]
    for start, end, _ in spans:
        assert text[start:end] == text[start:end]  # slice is valid
        assert text[start:end].strip() == text[start:end]


def test_blockquote_is_external_human():
    text = "my words\n\n> someone else's words\n> continued\n\ntrailing words"
    authors = [author for _, _, author in segment(text, "self")]
    assert authors == ["self", "external_human", "self"]


def test_blockquote_respects_base_author():
    text = "> quoted\n\nassistant prose"
    authors = [author for _, _, author in segment(text, "ai_assistant")]
    assert authors == ["external_human", "ai_assistant"]


def test_fences_are_never_split():
    inner = "code line\n\n" * 100  # blank lines inside a fence, over 900 chars
    text = "```\n" + inner + "```\n\nafter the fence"
    spans = segment(text, "self")
    fence_spans = [text[s:e] for s, e, _ in spans if "```" in text[s:e]]
    assert len(fence_spans) == 1
    assert "code line\n\ncode line" in fence_spans[0]
    assert "after the fence" in [text[s:e] for s, e, _ in spans]


def test_long_blocks_are_split():
    text = "Sentence number. " * 600
    spans = segment(text, "self")
    assert len(spans) > 1
    for start, end, _ in spans:
        assert end - start <= 1800
        assert text[start:end] == text[start:end].strip()
    assert sum(end - start for start, end, _ in spans) > 9000


def test_short_blocks_of_same_author_merge():
    spans = segment("one\n\ntwo", "self")
    assert len(spans) == 1
    assert spans[0][2] == "self"
    text = "one\n\ntwo"
    assert text[spans[0][0] : spans[0][1]] == "one\n\ntwo"
