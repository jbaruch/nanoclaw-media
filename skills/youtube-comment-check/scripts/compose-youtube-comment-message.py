#!/usr/bin/env python3
"""Compose the YouTube comment digest from a fetch-result JSON object.

Reads one fetch-result object from stdin and writes one JSON object to
stdout. Pure transformation: no network, clock, cursor, sending, or
persistence.

Success (exit 0):
    {"comment_count": N, "message": "<html digest>" | null}

`comment_count == 0` is a quiet-week result: exit 0, `message` is null.

On malformed JSON or an invalid required shape: no stdout, an
actionable path-based diagnostic on stderr, non-zero exit.

Comments within COMMENT_LIMIT Unicode code points are shown in full.
Longer comments get a bounded preview ending in an ellipsis and an exact
comment permalink. The preview is chosen before HTML-escaping.
"""

from __future__ import annotations

import html
import json
import sys
from urllib.parse import urlencode

COMMENT_LIMIT = 500


class ShapeError(ValueError):
    """Invalid fetch-result shape. `path` is a JSON pointer-style path."""

    def __init__(self, path: str, expected: str) -> None:
        self.path = path
        super().__init__(f"{path} {expected}")


def _require_str(value: object, path: str) -> str:
    if type(value) is not str:
        raise ShapeError(path, "must be a string")
    return value


def _require_id(value: object, path: str) -> str:
    identifier = _require_str(value, path)
    if not identifier.strip():
        raise ShapeError(path, "must be non-empty for a comment permalink")
    return identifier


def _preview(text: str) -> str:
    # Inspect the first excluded character too, since it may be whitespace.
    for end in range(COMMENT_LIMIT - 1, -1, -1):
        if text[end].isspace():
            return text[:end].rstrip() + "…"
    return text[: COMMENT_LIMIT - 1] + "…"


def _format_video(video: dict, path: str) -> tuple[str, int]:
    title = _require_str(video.get("title"), f"{path}.title")
    url = _require_str(video.get("url"), f"{path}.url")
    comments = video.get("comments")
    if not isinstance(comments, list):
        raise ShapeError(f"{path}.comments", "must be an array")
    lines = [f"<b>{html.escape(title, quote=False)}</b>", url]
    rendered = 0
    for index, comment in enumerate(comments):
        comment_path = f"{path}.comments[{index}]"
        if not isinstance(comment, dict):
            raise ShapeError(comment_path, "must be an object")
        author = _require_str(comment.get("author"), f"{comment_path}.author")
        text = _require_str(comment.get("text"), f"{comment_path}.text")
        shortened = len(text) > COMMENT_LIMIT
        display = _preview(text) if shortened else text
        line = f"{html.escape(author, quote=False)}: {html.escape(display, quote=False)}"
        if shortened:
            video_id = _require_id(video.get("id"), f"{path}.id")
            comment_id = _require_id(comment.get("id"), f"{comment_path}.id")
            query = urlencode({"v": video_id, "lc": comment_id})
            permalink = html.escape(f"https://www.youtube.com/watch?{query}")
            line += f' <a href="{permalink}">Read full comment</a>'
        lines.append(line)
        rendered += 1
    return "\n".join(lines), rendered


def compose(payload: object) -> dict:
    """Return the structured composer result for a parsed fetch-result object."""
    if not isinstance(payload, dict):
        raise ShapeError("$", "must be a JSON object")
    comment_count = payload.get("comment_count")
    if type(comment_count) is not int or comment_count < 0:
        raise ShapeError("$.comment_count", "must be a non-negative integer")
    videos = payload.get("videos")
    if not isinstance(videos, list):
        raise ShapeError("$.videos", "must be an array")
    blocks: list[str] = []
    rendered = 0
    for index, video in enumerate(videos):
        if not isinstance(video, dict):
            raise ShapeError(f"$.videos[{index}]", "must be an object")
        block, count = _format_video(video, f"$.videos[{index}]")
        rendered += count
        if count:
            blocks.append(block)
    if rendered != comment_count:
        raise ShapeError("$.comment_count", "must equal the number of comments")
    if comment_count == 0:
        return {"comment_count": 0, "message": None}
    header = f"🎬 <b>New YouTube comment(s)</b> ({comment_count})"
    return {"comment_count": comment_count, "message": header + "\n\n" + "\n\n".join(blocks)}


def main() -> int:
    raw = sys.stdin.buffer.read()
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        sys.stderr.write(
            "compose-youtube-comment-message: stdin is not valid UTF-8; "
            "pass one fetch-result object\n"
        )
        return 2
    try:
        payload = json.loads(text)
    except json.JSONDecodeError:
        sys.stderr.write(
            "compose-youtube-comment-message: stdin is not valid JSON; "
            "pass one fetch-result object\n"
        )
        return 2
    try:
        result = compose(payload)
    except ShapeError as exc:
        sys.stderr.write(f"compose-youtube-comment-message: {exc}\n")
        return 2
    sys.stdout.write(json.dumps(result, ensure_ascii=False) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
