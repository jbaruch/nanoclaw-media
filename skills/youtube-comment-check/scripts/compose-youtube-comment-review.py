#!/usr/bin/env python3
"""Compose an unsent, review-only card for an exact YouTube comment.

Stdin: one JSON object with a `candidate` and an optional `review`.
Exit 0: stdout is the Main send_message arguments or JSON null when the
review cannot be bound. Exit 2: unreadable input, invalid JSON, or a
non-object envelope; diagnostic on stderr and no stdout.

This script never sends a message. Delivery belongs to private Main.
"""

import json
import sys

from youtube_comment_review import compose_review_card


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
