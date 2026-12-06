#!/usr/bin/env python3
"""Save one YouTube digest batch and its reviewed cards. Never sends anything.

Prepare is invoked by prepare-youtube-comment-message.py --prepare-delivery.
Its stdout is null (no new comments) or {id, status, resumed, review_candidates};
source text is available only after digest acknowledgment.

CLI: youtube_comment_delivery.py COMMAND. Except for status, pass one JSON
object on stdin. stdout is one JSON value. See state-schema.md for commands.
Exit 0 on success, 2 for invalid input/state or I/O failure, with a diagnostic
on stderr and no stdout. Prepare also passes through fetch/composer failures.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

CURSOR = "/workspace/group/state/youtube-comment-check-cursor.json"
REVIEW_COMPOSER = Path(__file__).with_name("compose-youtube-comment-review.py")
STATUS = {"ready", "uncertain", "refused", "delivered"}
# Exact single-block errors from the native runner and host, before any
# transport attempt. An unsupported host may time out instead.
EXACT_HTML_REFUSALS = {
    "Exact HTML refused before queuing. Shorten the review card and retry.",
    "Error: Exact HTML refused. Use an owner-answer review card in private Main "
    "without sender, pin, topic, reply or internal tags.",
    "Error: Exact HTML refused. Use only enabled owner.answer.v1 buttons in "
    "private Main and keep the draft unsent if unavailable.",
}


class DeliveryError(ValueError):
    pass


def _check(condition, message):
    if not condition:
        raise DeliveryError(message)


@contextmanager
def _state(cursor):
    path = cursor.with_suffix(cursor.suffix + ".delivery")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            original = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            original = None
        if original is None:
            data = {"schema_version": 1, "reported_ids": [], "batch": None, "cards": {}}
        else:
            try:
                data = json.loads(original)
                _validate_state(data)
            except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
                raise DeliveryError("invalid delivery state; inspect it before retrying") from exc
        before = json.dumps(data)
        yield data
        updated = json.dumps(data)
        if updated != before:
            _write(path, updated + "\n")


def _validate_state(data):
    def strings(items):
        return isinstance(items, list) and all(isinstance(item, str) and item for item in items)

    def record(item):
        return (
            isinstance(item["id"], str)
            and item["status"] in STATUS
            and (item["status"] != "uncertain" or isinstance(item["attempt_id"], str))
            and (item["status"] != "delivered" or item["receipt"] in {"Message sent.", "observed"})
            and isinstance(item["args"]["text"], str)
        )

    batch = data["batch"]
    _check(
        type(data["schema_version"]) is int
        and data["schema_version"] == 1
        and strings(data["reported_ids"])
        and (
            batch is None
            or (
                record(batch)
                and strings(batch["comment_ids"])
                and isinstance(batch["candidates"], dict)
            )
        )
        and all(
            record(card) and card["id"] == key and isinstance(card["target"], dict)
            for key, card in data["cards"].items()
        ),
        "invalid delivery state",
    )


def _write(path, text):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(
            dir=path.parent, delete=False, mode="w", encoding="utf-8"
        ) as file:
            tmp = file.name
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        os.replace(tmp, path)
        tmp = None
    finally:
        if tmp is not None:
            os.unlink(tmp)


def _new_record(args, **fields):
    return {"id": uuid4().hex, "status": "ready", "args": args, **fields}


def _summary(record):
    fields = ("id", "status", "target", "attempt_id", "attempted_at")
    return {key: record[key] for key in fields if key in record}


def _batch_result(data, resumed):
    batch = data["batch"]
    done = {card["target"]["comment_id"] for card in data["cards"].values()}
    return {
        **_summary(batch),
        "resumed": resumed,
        "review_candidates": [
            candidate for key, candidate in batch["candidates"].items() if key not in done
        ]
        if batch["status"] == "delivered"
        else [],
    }


def prepare_cli(cursor, fetch_digest):
    try:
        # Hold the lock until the digest snapshot is saved. A second wake
        # must not prepare a competing batch from the same cursor.
        with _state(cursor) as data:
            resumed = data["batch"] is not None
            if not resumed:
                result = fetch_digest(set(data["reported_ids"]))
                sys.stderr.buffer.write(result.stderr)
                if result.returncode != 0:
                    return result.returncode
                digest = json.loads(result.stdout)
                if digest["comment_count"]:
                    data["batch"] = _new_record(
                        # A quoted comment is not a question to the owner.
                        {"text": digest["message"] + "\n\nEnd of YouTube comment digest."},
                        comment_ids=digest["comment_ids"],
                        candidates={c["comment_id"]: c for c in digest["review_candidates"]},
                    )
            output = _batch_result(data, resumed) if data["batch"] else None
        print(json.dumps(output))
        return 0
    except (OSError, ValueError, RecursionError) as exc:
        return _diagnostic(exc)


def _stage(data, payload):
    batch = data["batch"]
    _check(
        batch and batch["id"] == payload.get("id") and batch["status"] == "delivered",
        "review requires the current acknowledged digest",
    )
    review = payload.get("review")
    target = review.get("target") if isinstance(review, dict) else None
    native_id = target.get("comment_id") if isinstance(target, dict) else None
    candidate = batch["candidates"].get(native_id) if isinstance(native_id, str) else None
    if not candidate or any(
        card["target"]["comment_id"] == native_id for card in data["cards"].values()
    ):
        return None
    result = subprocess.run(
        [sys.executable, str(REVIEW_COMPOSER)],
        input=json.dumps({"candidate": candidate, "review": review}),
        text=True,
        capture_output=True,
        check=False,
    )
    if result.returncode:
        raise DeliveryError("review composer failed; no card was staged")
    args = json.loads(result.stdout)
    if args is None:
        return None
    card = _new_record(args, target=target, reviewed_draft=review["reviewed_draft"])
    data["cards"][card["id"]] = card
    return _summary(card)


def _receipt(payload, *, exact_html):
    text = payload.get("text")
    # The host omits isError in a successful MCP result. Only absence, not
    # an explicit null or any other non-boolean value, defaults to false.
    is_error = payload.get("is_error", False)
    if is_error is False and text == "Message sent.":
        return "delivered", text
    # Only known pre-transport refusals. Other errors, missing output and
    # timeouts cannot prove that Telegram never accepted the message.
    if is_error is True and isinstance(text, str) and exact_html and text in EXACT_HTML_REFUSALS:
        return "refused", None
    if (
        is_error is True
        and isinstance(text, str)
        and text.startswith(
            (
                "Not sent: this message to the main chat ends with a question",
                "Error: Button card refused:",
                "Error: Message refused: this group cannot send to that chat.",
            )
        )
    ):
        return "refused", None
    return "uncertain", None


def _command(data, command, payload):
    batch = data["batch"]
    cards = data["cards"]
    if command == "status":
        return {
            "digest": _summary(batch) if batch else None,
            "cards": [_summary(card) for card in cards.values()],
        }
    if command == "stage":
        return _stage(data, payload)
    key = payload.get("id")
    _check(isinstance(key, str), "pass the saved delivery id")
    record = batch if batch and batch["id"] == key else cards.get(key)
    _check(record is not None, "unknown delivery id")
    if command == "inspect":
        return record
    if command == "finish":
        _check(record is batch and record["status"] == "delivered", "digest not acknowledged")
        data["reported_ids"] = sorted(set(data["reported_ids"]) | set(batch["comment_ids"]))
        data["batch"] = None
        data["cards"] = {k: c for k, c in cards.items() if c["status"] != "delivered"}
        return {"status": "finished"}
    if command == "begin":
        retry = payload.get("retry") is True
        _check(
            record["status"] == ("refused" if retry else "ready"),
            "delivery is not ready; inspect its status before retrying",
        )
        if record is not batch:
            _check(not retry, "review card delivery cannot be retried; draft retained locally")
            _check(
                record["args"].get("exact_html") is True,
                "legacy review card is not exact HTML; draft retained locally",
            )
        record.update(
            status="uncertain", attempt_id=uuid4().hex, attempted_at=datetime.now(UTC).isoformat()
        )
        return {**_summary(record), "args": record["args"]}
    _check(
        record["status"] == "uncertain" and record["attempt_id"] == payload.get("attempt_id"),
        "no matching unresolved delivery attempt",
    )
    if command == "record":
        status, receipt = _receipt(payload, exact_html=record["args"].get("exact_html") is True)
    else:
        observed = payload.get("observed")
        _check(
            observed in ("present", "absent"),
            "verify the original card or digest in the chat first",
        )
        status, receipt = ("delivered", "observed") if observed == "present" else ("refused", None)
    record["status"] = status
    if receipt:
        record["receipt"] = receipt
    return _summary(record)


def _diagnostic(exc):
    detail = str(exc) if isinstance(exc, DeliveryError) else "could not read or write delivery data"
    print(f"youtube-comment-delivery: {detail}", file=sys.stderr)
    return 2


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument(
        "command", choices=("status", "inspect", "stage", "begin", "record", "resolve", "finish")
    )
    args = parser.parse_args()
    try:
        payload = {} if args.command == "status" else json.load(sys.stdin)
        _check(isinstance(payload, dict), "pass one JSON object on stdin")
        with _state(Path(os.environ.get("YOUTUBE_COMMENT_CHECK_CURSOR", CURSOR))) as data:
            output = _command(data, args.command, payload)
        print(json.dumps(output))
        return 0
    except (OSError, ValueError, RecursionError) as exc:
        return _diagnostic(exc)


if __name__ == "__main__":
    sys.exit(main())
