#!/usr/bin/env python3
"""Stamp the success cursor for `tessl__youtube-comment-check`.

Usage:
    stamp-cursor.py [--cursor PATH] [--fetch-started-at UTC_ISO_Z]

`--cursor` defaults to `$YOUTUBE_COMMENT_CHECK_CURSOR`, else
`<state_dir>/youtube-comment-check-cursor.json`.

Atomic-writes the cursor with the current UTC timestamp as last_run for
cadence. --fetch-started-at sets the fetch watermark from a successful
empty fetch or a finished batch. It must not be in the future.

Schema (v2 when a watermark is supplied):
    {
      "schema_version": 2,
      "last_run": "<completion UTC ISO with trailing Z>",
      "fetch_started_at": "<fetch-start UTC ISO with trailing Z>"
    }

Without a watermark, the legacy invocation writes v1 with last_run only.
Stdout, one JSON line:
    {status: "stamped", last_run, cursor_path, fetch_started_at?}

Exit codes:
    0 — cursor stamped
    2 — invalid watermark or write failure; diagnostic on stderr, no stdout

Per `coding-policy: stateful-artifacts`, this script is the OWNER of
the cursor file: only it migrates shapes (bump `SUPPORTED_SCHEMA`,
write the new shape on stamp). Readers accept v1 and v2 and treat any
unsupported `schema_version` as "no usable prior state".
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from datetime import UTC, datetime
from pathlib import Path

DEFAULT_CURSOR_PATH = "/workspace/group/state/youtube-comment-check-cursor.json"
SUPPORTED_SCHEMA = 2


def _atomic_write_text(path: Path, content: str, default_mode: int = 0o644) -> None:
    """Write `content` to `path` atomically — temp file in the same
    directory, fsync, os.replace.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        target_mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        target_mode = default_mode

    tmp_path: str | None = None
    try:
        with tempfile.NamedTemporaryFile(
            "w",
            dir=str(path.parent),
            delete=False,
            prefix=f".{path.name}.",
            suffix=".tmp",
            encoding="utf-8",
        ) as tf:
            tmp_path = tf.name
            tf.write(content)
            tf.flush()
            os.fsync(tf.fileno())
        os.chmod(tmp_path, target_mode)
        os.replace(tmp_path, path)
        tmp_path = None
    finally:
        if tmp_path is not None:
            try:
                os.unlink(tmp_path)
            except FileNotFoundError:
                pass


def stamp(cursor_path: Path, now_utc: datetime, *, fetch_started_at: str | None = None) -> dict:
    """Pure stamp function — returns the payload that lands on stdout."""
    iso = now_utc.strftime("%Y-%m-%dT%H:%M:%SZ")
    record = {
        "schema_version": 1 if fetch_started_at is None else SUPPORTED_SCHEMA,
        "last_run": iso,
    }
    watermark = {}
    if fetch_started_at is not None:
        start = datetime.strptime(fetch_started_at, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=UTC)
        if start.strftime("%Y-%m-%dT%H:%M:%SZ") != fetch_started_at or start > now_utc:
            raise ValueError("invalid fetch watermark")
        watermark = {"fetch_started_at": fetch_started_at}
        record.update(watermark)
    _atomic_write_text(cursor_path, json.dumps(record, indent=2) + "\n")
    return {
        "status": "stamped",
        "last_run": iso,
        "cursor_path": str(cursor_path),
        **watermark,
    }


def main() -> int:
    doc = __doc__ or ""
    parser = argparse.ArgumentParser(description=doc.splitlines()[0] if doc else None)
    parser.add_argument(
        "--cursor",
        default=os.environ.get("YOUTUBE_COMMENT_CHECK_CURSOR", DEFAULT_CURSOR_PATH),
        help="Path to the cursor file (default: %(default)s).",
    )
    parser.add_argument("--fetch-started-at", help="Confirmed fetch watermark in UTC ISO with Z.")
    args = parser.parse_args()

    cursor_path = Path(args.cursor)
    now_utc = datetime.now(UTC)

    try:
        payload = stamp(cursor_path, now_utc, fetch_started_at=args.fetch_started_at)
    except ValueError:
        sys.stderr.write(
            "stamp-cursor: pass the confirmed fetch_started_at as YYYY-MM-DDTHH:MM:SSZ "
            "and check that it is not in the future\n"
        )
        return 2
    except OSError:
        sys.stderr.write("stamp-cursor: write failed; check the cursor path and its permissions\n")
        return 2

    sys.stdout.write(json.dumps(payload) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
