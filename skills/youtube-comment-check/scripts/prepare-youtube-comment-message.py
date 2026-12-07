#!/usr/bin/env python3
"""Fetch and compose one YouTube comment digest.

This executable owns the boundary between the existing fetcher and composer.
It invokes both with fixed argument vectors. The legacy modes pass the
fetcher's stdout bytes directly to the composer's stdin.

Success (exit 0), one JSON value on stdout:
- Default: {comment_count, message}, with message null if the count is zero.
- --include-review-candidates: {comment_count, message, review_candidates}.
  Each candidate is {channel_id, video_id, comment_id, source_text}.
- --prepare-delivery: {id, status, resumed, review_candidates, attempt_id?,
  attempted_at?, pass_id?}, after filtering reported IDs. Candidates and a
  pass_id are available only for an acknowledged batch. With no new comments
  returns null, or {fetch_started_at} if --include-empty-watermark is also set.

Fetcher or composer failure: no stdout, diagnostic on stderr, and the
child's non-zero exit code. Invalid delivery data, I/O or invocation errors
exit 2. The caller must not send or stamp the cursor after a non-zero exit.
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
# Same cursor contract as the precheck and stamp-cursor.py (state-schema.md):
# the env override must reach the fetcher, or it reads a different cursor
# than the one Step 3 stamps.
DEFAULT_CURSOR_PATH = "/workspace/group/state/youtube-comment-check-cursor.json"
CURSOR_ENV = "YOUTUBE_COMMENT_CHECK_CURSOR"
CHANNEL_ID = "UCZ8-VX2SiAIBE7guw7NG-Sg"


def build_fetch_command(cursor_path: str) -> tuple[str, ...]:
    """Fixed fetcher argv, reading the given cursor."""
    return (
        sys.executable,
        str(SCRIPT_DIR / "fetch-youtube-comments.py"),
        "--channel-id",
        CHANNEL_ID,
        "--days",
        "7",
        "--cursor",
        cursor_path,
        "--max-days",
        "35",
    )


def resolve_cursor_path() -> str:
    """The cursor path the precheck and stamp-cursor.py also resolve."""
    return os.environ.get(CURSOR_ENV, DEFAULT_CURSOR_PATH)


COMPOSER_COMMAND = (
    sys.executable,
    str(SCRIPT_DIR / "compose-youtube-comment-message.py"),
)


@dataclass(frozen=True)
class HandoffResult:
    """Captured result of the fetch-to-composer handoff."""

    returncode: int
    stdout: bytes
    stderr: bytes


def _remedy(stage: str) -> str:
    script = (
        "fetch-youtube-comments.py" if stage == "fetcher" else "compose-youtube-comment-message.py"
    )
    return (
        f"verify {SCRIPT_DIR / script} is installed and runs "
        "(reinstall jbaruch/nanoclaw-media if it is missing), then retry the check"
    )


def _child_failure(stage: str, returncode: int, stderr: bytes) -> HandoffResult:
    diagnostic = stderr
    if not diagnostic:
        diagnostic = (
            f"prepare-youtube-comment-message: {stage} exited with status {returncode} and no "
            f"diagnostic — {_remedy(stage)}\n"
        ).encode()
    return HandoffResult(returncode=returncode or 1, stdout=b"", stderr=diagnostic)


def _launch_failure(stage: str, exc: OSError) -> HandoffResult:
    """The child could not start at all: say why and what to do."""
    message = (
        f"prepare-youtube-comment-message: could not start the {stage}: {exc} — {_remedy(stage)}\n"
    )
    return HandoffResult(returncode=2, stdout=b"", stderr=message.encode())


def _review_candidates(fetched_stdout: bytes) -> list[dict[str, str]]:
    """Project the digest-validated fetch result without reading the preview."""
    return [
        {
            "channel_id": CHANNEL_ID,
            "video_id": video["id"],
            "comment_id": comment["id"],
            "source_text": comment["text"],
        }
        for video in json.loads(fetched_stdout)["videos"]
        for comment in video["comments"]
        if isinstance(video.get("id"), str)
        and video["id"].strip()
        and isinstance(comment.get("id"), str)
        and comment["id"].strip()
        and comment["text"].strip()
    ]


def handoff(
    fetch_command: Sequence[str],
    composer_command: Sequence[str],
    *,
    include_review_candidates: bool = False,
    reported_ids: set[str] | None = None,
) -> HandoffResult:
    """Run fetch then compose, preserving raw bytes unless filtering reported IDs."""
    try:
        fetched = subprocess.run(
            fetch_command,
            capture_output=True,
            check=False,
            shell=False,
        )
    except OSError as exc:
        return _launch_failure("fetcher", exc)

    if fetched.returncode != 0:
        return _child_failure("fetcher", fetched.returncode, fetched.stderr)

    raw = fetched.stdout
    comment_ids = None
    if reported_ids is not None:
        try:
            payload = json.loads(raw)
            videos = payload["videos"]
            count = payload["comment_count"]
            if (
                type(count) is not int
                or not isinstance(videos, list)
                or any(not isinstance(video["comments"], list) for video in videos)
                or count != sum(len(video["comments"]) for video in videos)
            ):
                raise ValueError
            seen = set(reported_ids)
            for video in videos:
                keep = []
                for comment in video["comments"]:
                    native_id = comment["id"]
                    if not isinstance(native_id, str) or not native_id.strip():
                        raise ValueError
                    if native_id not in seen:
                        keep.append(comment)
                        seen.add(native_id)
                video["comments"] = keep
            comment_ids = sorted(seen - reported_ids)
            payload["comment_count"] = len(comment_ids)
            raw = json.dumps(payload).encode()
        except (KeyError, TypeError, ValueError, RecursionError):
            return HandoffResult(
                2, b"", b"prepare-youtube-comment-message: invalid native IDs or fetch result\n"
            )

    try:
        composed = subprocess.run(
            composer_command,
            input=raw,
            capture_output=True,
            check=False,
            shell=False,
        )
    except OSError as exc:
        return _launch_failure("composer", exc)

    if composed.returncode != 0:
        return _child_failure("composer", composed.returncode, composed.stderr)

    stdout = composed.stdout
    if include_review_candidates:
        digest = json.loads(stdout)
        digest["review_candidates"] = _review_candidates(raw)
        if comment_ids is not None:
            digest["comment_ids"] = comment_ids
        stdout = (json.dumps(digest) + "\n").encode()

    return HandoffResult(
        returncode=0,
        stdout=stdout,
        stderr=fetched.stderr + composed.stderr,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--include-review-candidates", action="store_true")
    mode.add_argument("--prepare-delivery", action="store_true")
    parser.add_argument("--include-empty-watermark", action="store_true")
    args = parser.parse_args()
    if args.include_empty_watermark and not args.prepare_delivery:
        parser.error("--include-empty-watermark requires --prepare-delivery")
    cursor = resolve_cursor_path()
    if args.prepare_delivery:
        from youtube_comment_delivery import prepare_cli

        return prepare_cli(
            Path(cursor),
            lambda reported: handoff(
                build_fetch_command(cursor),
                COMPOSER_COMMAND,
                include_review_candidates=True,
                reported_ids=reported,
            ),
            include_empty_watermark=args.include_empty_watermark,
        )
    result = handoff(
        build_fetch_command(cursor),
        COMPOSER_COMMAND,
        include_review_candidates=args.include_review_candidates,
    )
    sys.stdout.buffer.write(result.stdout)
    sys.stderr.buffer.write(result.stderr)
    return result.returncode


if __name__ == "__main__":
    sys.exit(main())
