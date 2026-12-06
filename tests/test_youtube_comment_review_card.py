import html
import json
import subprocess
import sys

import pytest

from conftest import REPO_ROOT, _load

SCRIPT = "skills/youtube-comment-check/scripts/compose-youtube-comment-review.py"
review_card = _load(
    "youtube_comment_review_under_test",
    "skills/youtube-comment-check/scripts/youtube_comment_review.py",
)
CHANNEL = "UCZ8-VX2SiAIBE7guw7NG-Sg"
VIDEO = "dQw4w9WgXcQ"
TARGET = {"channel_id": CHANNEL, "video_id": VIDEO, "comment_id": "UgxQuestion"}
QUESTION = {**TARGET, "source_text": "x" * 101 + "\nWhere’s the example?"}
PRAISE = {**TARGET, "comment_id": "UgxPraise", "source_text": "Great video!"}
DRAFT = "Thanks! The example is in the description."
REVIEW = {"target": TARGET, "reviewed_draft": DRAFT}


def _run(raw: bytes):
    script = REPO_ROOT / SCRIPT
    return subprocess.run(
        [sys.executable, script], input=raw, capture_output=True, timeout=10, check=False
    )


@pytest.mark.parametrize("raw", [b"{private comment", b"[]", b"\xff"])
def test_invalid_cli_input_fails_without_echoing_source(raw):
    proc = _run(raw)
    assert proc.returncode == 2
    assert proc.stdout == b""
    assert b"pass one UTF-8 JSON object" in proc.stderr
    assert raw not in proc.stderr


@pytest.mark.parametrize(
    "review", [None, {**REVIEW, "target": {**TARGET, "comment_id": "thread-2"}}]
)
def test_unbound_cli_review_outputs_null(review):
    proc = _run(json.dumps({"candidate": QUESTION, "review": review}).encode())
    assert proc.returncode == 0
    assert json.loads(proc.stdout) is None


def test_only_reviewed_candidate_produces_an_unsent_card():
    cards = [
        card
        for candidate, review in ((PRAISE, None), (QUESTION, REVIEW))
        if (card := review_card.compose_review_card(candidate, review)) is not None
    ]
    assert len(cards) == 1
    (card,) = cards
    assert set(card) == {"text", "buttons", "exact_html"}
    assert card["exact_html"] is True
    assert "review only, nothing will be posted" in card["text"]
    assert (
        '<a href="https://www.youtube.com/watch?v=dQw4w9WgXcQ&amp;lc=UgxQuestion">'
        "Original comment</a>"
    ) in card["text"]
    assert card["text"].endswith(f"\n\n<blockquote>{DRAFT}</blockquote>")
    assert card["buttons"] == [
        [
            {
                "label": "Review draft",
                "action": "owner.answer.v1",
                "payload": {"label": "Review draft"},
            },
            {"label": "Skip", "action": "owner.answer.v1", "payload": {"label": "Skip"}},
        ]
    ]


def test_draft_markup_is_inert_and_rendered_text_is_verbatim():
    draft = "  <b>Example</b> & details\n**bold** _literal_ [link](https://example.com)\n"
    draft += "```\ncode\n```\n`inline` &quot; <internal>keep</internal>  "
    card = review_card.compose_review_card(QUESTION, {**REVIEW, "reviewed_draft": draft})
    assert card is not None
    # Exact HTML bypasses Markdown rewriting. Draft content stays inside
    # the quoted span and decodes back to the exact reviewed text.
    span = card["text"].strip().split("\n\n", 1)[1]
    assert span.startswith("<blockquote>") and span.endswith("</blockquote>")
    rendered_draft = span.removeprefix("<blockquote>").removesuffix("</blockquote>")
    assert "<b>" not in rendered_draft
    assert "```" in rendered_draft
    assert html.unescape(rendered_draft) == draft


@pytest.mark.parametrize("field", ["channel_id", "video_id", "comment_id"])
def test_missing_target_field_prevents_composition(field):
    candidate = {key: value for key, value in QUESTION.items() if key != field}
    assert review_card.compose_review_card(candidate, REVIEW) is None


@pytest.mark.parametrize(
    ("field", "different"),
    [("channel_id", "UCOther"), ("video_id", "12345678901"), ("comment_id", "thread-2")],
)
def test_mismatched_review_target_prevents_composition(field, different):
    review = {**REVIEW, "target": {**TARGET, field: different}}
    assert review_card.compose_review_card(QUESTION, review) is None


@pytest.mark.parametrize(
    "target", [{**TARGET, "channel_id": "UCOther"}, {**TARGET, "comment_id": "id&v=wrong"}]
)
def test_invalid_target_cannot_be_used_even_when_review_matches(target):
    candidate = {**QUESTION, **target}
    assert review_card.compose_review_card(candidate, {**REVIEW, "target": target}) is None


@pytest.mark.parametrize("draft", [None, "", " \n"])
def test_unresolved_review_produces_no_card(draft):
    assert review_card.compose_review_card(QUESTION, {**REVIEW, "reviewed_draft": draft}) is None
