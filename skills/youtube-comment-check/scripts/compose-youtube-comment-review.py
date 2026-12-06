#!/usr/bin/env python3
"""Compose an unsent, review-only card for an exact YouTube comment.

Stdin: one JSON object with a `candidate` and an optional `review`.
Exit 0: stdout is the Main send_message arguments or JSON null when the
review cannot be bound. Exit 2: unreadable input, invalid JSON, or a
non-object envelope; diagnostic on stderr and no stdout.

This script never sends a message. Delivery belongs to private Main.
"""

import html
import json
import re
import sys
from typing import TypedDict

# This must match the channel selected by prepare-youtube-comment-message.py.
CHANNEL_ID = "UCZ8-VX2SiAIBE7guw7NG-Sg"


class CommentTarget(TypedDict):
    channel_id: str
    video_id: str
    comment_id: str


class CommentCandidate(CommentTarget):
    source_text: str


class EditorialReview(TypedDict):
    target: CommentTarget
    reviewed_draft: str


def compose_review_card(
    candidate: CommentCandidate | None, review: EditorialReview | None = None
) -> dict | None:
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


def main() -> int:
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
    except (OSError, ValueError, RecursionError):
        payload = None
    if not isinstance(payload, dict):
        print(
            "compose-youtube-comment-review: pass one UTF-8 JSON object on stdin", file=sys.stderr
        )
        return 2
    card = compose_review_card(payload.get("candidate"), payload.get("review"))
    print(json.dumps(card))
    return 0


if __name__ == "__main__":
    sys.exit(main())
