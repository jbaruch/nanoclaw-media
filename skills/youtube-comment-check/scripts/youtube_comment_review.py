"""Pure composition of a review-only card for an exact YouTube comment."""

import html
import re

# This must match the channel selected by prepare-youtube-comment-message.py.
CHANNEL_ID = "UCZ8-VX2SiAIBE7guw7NG-Sg"


def compose_review_card(candidate: object, review: object = None) -> dict | None:
    """Return private Main message arguments, or None if review cannot be bound."""
    if not isinstance(candidate, dict) or not isinstance(review, dict):
        return None
    channel = candidate.get("channel_id")
    video = candidate.get("video_id")
    comment = candidate.get("comment_id")
    source = candidate.get("source_text")
    draft = review.get("reviewed_draft")
    if (
        channel != CHANNEL_ID
        or not isinstance(video, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]{11}", video)
        or not isinstance(comment, str)
        or not re.fullmatch(r"[A-Za-z0-9_-]+", comment)
        or not isinstance(source, str)
        or not source.strip()
        or not isinstance(draft, str)
        or not draft.strip()
    ):
        return None
    target = {"channel_id": channel, "video_id": video, "comment_id": comment}
    if review.get("target") != target:
        return None

    permalink = f"https://www.youtube.com/watch?v={video}&lc={comment}"
    # Exact HTML bypasses Markdown conversion. Escape the reviewed text as
    # data, without changing whitespace or Markdown punctuation.
    literal_draft = html.escape(draft, quote=False)
    return {
        "exact_html": True,
        "text": (
            "YouTube reply draft (review only, nothing will be posted)\n"
            f'<a href="{html.escape(permalink)}">Original comment</a>\n\n'
            f"<blockquote>{literal_draft}</blockquote>"
        ),
        "buttons": [
            [
                {"label": label, "action": "owner.answer.v1", "payload": {"label": label}}
                for label in ("Review draft", "Skip")
            ]
        ],
    }
