#!/usr/bin/env python3
"""Save one YouTube digest batch and its reviewed cards. Never sends anything.

CLI: youtube_comment_delivery.py COMMAND. Except for status, pass one JSON
object on stdin. Successful stdout (exit 0) is one JSON value:

- status: {digest, cards}, where digest is a summary or null and cards is
  an array of summaries. A summary has {id, status, target?, attempt_id?,
  attempted_at?}. A target has {channel_id, video_id, comment_id}.
- inspect: the full record with {id, status, args}, plus any attempt and
  receipt/refusal/observation/prior_attempts fields. Digests have comment_ids
  and may have fetch_started_at, candidates (keyed by comment_id) and pass_id.
  Cards have target and reviewed_draft, and may have batch_id and
  exact_tool_declared.
- begin: a digest summary with args {text}.
- stage-and-begin: null, a local_only summary, or a card summary with args
  {text, exact_html, buttons}. Buttons are rows of {label, action, payload}.
- record: a summary, adding {pass_id, review_candidates} on digest
  acknowledgment. Candidates are {channel_id, video_id, comment_id, source_text}.
- resolve: a summary with the resulting status.
- finish: {status: "finished", fetch_started_at?}. Older batches have no
  watermark. No result is emitted until the journal write succeeds.

prepare_cli (via prepare-youtube-comment-message.py --prepare-delivery)
returns a summary with {resumed, review_candidates, pass_id?}, or null
when empty (or {fetch_started_at} with --include-empty-watermark).
Exit 2 means invalid input/state or I/O failure, with a diagnostic on stderr
and no stdout. Preparation also passes through fetch/composer failures.
"""

from __future__ import annotations

import argparse
import fcntl
import json
import os
import sys
import tempfile
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from youtube_comment_review import compose_review_card

CURSOR = "/workspace/group/state/youtube-comment-check-cursor.json"
JOURNAL_SCHEMA = 3
STATUS = {"ready", "uncertain", "refused", "delivered"}
EXACT_TOOL = "mcp__nanoclaw__send_message"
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
    try:
        path = cursor.with_suffix(cursor.suffix + ".delivery")
    except ValueError as exc:
        raise DeliveryError("set YOUTUBE_COMMENT_CHECK_CURSOR to a cursor file path") from exc
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.with_suffix(path.suffix + ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        try:
            original = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            original = None
        except UnicodeDecodeError as exc:
            raise DeliveryError("invalid delivery state; inspect it before retrying") from exc
        if original is None:
            data = {
                "schema_version": JOURNAL_SCHEMA,
                "reported_ids": [],
                "batch": None,
                "closed_batches": {},
                "cards": {},
            }
            before = json.dumps(data)
        else:
            try:
                data = json.loads(original)
                _validate_state(data, version=data["schema_version"])
                before = json.dumps(data)
                if data["schema_version"] == 1:
                    _migrate_v1(data)
                if data["schema_version"] == 2:
                    # Existing fetches did not capture a watermark. Do not
                    # invent one during migration or invalidate their receipts.
                    data["schema_version"] = JOURNAL_SCHEMA
                    _validate_state(data, version=JOURNAL_SCHEMA)
            except (AttributeError, KeyError, TypeError, ValueError, RecursionError) as exc:
                raise DeliveryError("invalid delivery state; inspect it before retrying") from exc
        yield data
        updated = json.dumps(data)
        if updated != before:
            _write(path, updated + "\n")


def _migrate_v1(data):
    data.update(schema_version=2, closed_batches={})
    for item in [data["batch"], *data["cards"].values()]:
        if item and item.get("receipt") == "observed":
            del item["receipt"]
            item["observation"] = "present"
    for card in data["cards"].values():
        if card["status"] == "ready":
            card["status"] = "local_only"


def _validate_state(data, *, version):
    def strings(items):
        return isinstance(items, list) and all(isinstance(item, str) and item for item in items)

    def record(item, statuses):
        return (
            isinstance(item["id"], str)
            and item["status"] in statuses
            and (item["status"] != "uncertain" or isinstance(item["attempt_id"], str))
            and (
                item["status"] != "delivered"
                or item.get("receipt")
                in ({"Message sent.", "observed"} if version == 1 else {"Message sent."})
                or (version >= 2 and item.get("observation") == "present")
            )
            and isinstance(item["args"]["text"], str)
        )

    def watermark(item):
        if "fetch_started_at" not in item:
            return True  # Older batches can close but must not supply a stamp.
        value = item["fetch_started_at"]
        return (
            isinstance(value, str)
            and datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ").strftime("%Y-%m-%dT%H:%M:%SZ")
            == value
        )

    batch = data["batch"]
    _check(
        type(version) is int
        and version in (1, 2, JOURNAL_SCHEMA)
        and strings(data["reported_ids"])
        and (
            batch is None
            or (
                record(batch, STATUS)
                and strings(batch["comment_ids"])
                and isinstance(batch["candidates"], dict)
                and watermark(batch)
            )
        )
        and all(
            record(card, STATUS if version == 1 else (STATUS - {"ready"}) | {"local_only"})
            and card["id"] == key
            and isinstance(card["target"]["comment_id"], str)
            and isinstance(card["reviewed_draft"], str)
            for key, card in data["cards"].items()
        )
        and (
            version == 1
            or all(
                record(closed, {"delivered"})
                and closed["id"] == key
                and strings(closed["comment_ids"])
                and watermark(closed)
                for key, closed in data["closed_batches"].items()
            )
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
        **({"pass_id": batch["pass_id"]} if "pass_id" in batch else {}),
        "review_candidates": [
            candidate for key, candidate in batch["candidates"].items() if key not in done
        ]
        if batch["status"] == "delivered"
        else [],
    }


def _fetch_start():
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def prepare_cli(cursor, fetch_digest, *, include_empty_watermark=False):
    try:
        # Hold the lock until the digest snapshot is saved. A second wake
        # must not prepare a competing batch from the same cursor.
        with _state(cursor) as data:
            resumed = data["batch"] is not None
            output = None
            if not resumed:
                fetch_started_at = _fetch_start()
                result = fetch_digest(set(data["reported_ids"]))
                sys.stderr.buffer.write(result.stderr)
                if result.returncode != 0:
                    return result.returncode
                digest = json.loads(result.stdout)
                if digest["comment_count"]:
                    data["batch"] = _new_record(
                        # A quoted comment is not a question to the owner.
                        {"text": digest["message"] + "\n\nEnd of YouTube comment digest."},
                        fetch_started_at=fetch_started_at,
                        comment_ids=digest["comment_ids"],
                        candidates={c["comment_id"]: c for c in digest["review_candidates"]},
                    )
                elif include_empty_watermark:
                    output = {"fetch_started_at": fetch_started_at}
            if data["batch"] and data["batch"]["status"] == "delivered":
                data["batch"]["pass_id"] = uuid4().hex
            if data["batch"]:
                output = _batch_result(data, resumed)
        print(json.dumps(output))
        return 0
    except (DeliveryError, OSError) as exc:
        return _diagnostic(exc)
    except (KeyError, TypeError, ValueError, RecursionError):
        return _diagnostic(
            DeliveryError("invalid fetch or composer output; verify the installed scripts")
        )


def _declares_exact_html(tool):
    """Check the current session's advertised contract, supplied by its caller."""
    if not isinstance(tool, dict) or tool.get("name") != EXACT_TOOL:
        return False
    schema = tool.get("inputSchema")
    properties = schema.get("properties") if isinstance(schema, dict) else None
    field = properties.get("exact_html") if isinstance(properties, dict) else None
    return isinstance(field, dict) and field.get("type") == "boolean"


def _stage_and_begin(data, payload):
    batch = data["batch"]
    _check(
        batch and batch["id"] == payload.get("id") and batch["status"] == "delivered",
        "review requires the current acknowledged digest",
    )
    _check(
        "pass_id" in batch and batch["pass_id"] == payload.get("pass_id"),
        "review requires the active pass",
    )
    review = payload.get("review")
    target = review.get("target") if isinstance(review, dict) else None
    native_id = target.get("comment_id") if isinstance(target, dict) else None
    candidate = batch["candidates"].get(native_id) if isinstance(native_id, str) else None
    if not candidate or any(
        card["target"]["comment_id"] == native_id for card in data["cards"].values()
    ):
        return None
    args = compose_review_card(candidate, review)
    if args is None:
        return None
    card = _new_record(
        args, batch_id=batch["id"], target=target, reviewed_draft=review["reviewed_draft"]
    )
    data["cards"][card["id"]] = card
    if not _declares_exact_html(payload.get("tool")):
        card["status"] = "local_only"
        return _summary(card)
    card["exact_tool_declared"] = True
    return _start_attempt(card)


def _start_attempt(record):
    if "attempt_id" in record:
        fields = ("attempt_id", "attempted_at", "status", "receipt", "refusal", "observation")
        record.setdefault("prior_attempts", []).append(
            {field: record.pop(field) for field in fields if field in record}
        )
    record.update(
        status="uncertain", attempt_id=uuid4().hex, attempted_at=datetime.now(UTC).isoformat()
    )
    return {**_summary(record), "args": record["args"]}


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
        return "refused", text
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
        return "refused", text
    return "uncertain", None


def _command(data, command, payload):
    batch = data["batch"]
    cards = data["cards"]
    if command == "status":
        return {
            "digest": _summary(batch) if batch else None,
            "cards": [_summary(card) for card in cards.values()],
        }
    if command == "stage-and-begin":
        return _stage_and_begin(data, payload)
    key = payload.get("id")
    _check(isinstance(key, str), "pass the saved delivery id")
    record = batch if batch and batch["id"] == key else cards.get(key)
    if command == "inspect" and record is None:
        record = data["closed_batches"].get(key)
    _check(record is not None, "unknown delivery id")
    if command == "inspect":
        return record
    if command == "finish":
        _check(record is batch and record["status"] == "delivered", "digest not acknowledged")
        data["reported_ids"] = sorted(set(data["reported_ids"]) | set(batch["comment_ids"]))
        closed = {k: v for k, v in batch.items() if k not in {"pass_id", "candidates"}}
        data["closed_batches"][key] = closed
        data["batch"] = None
        result = {"status": "finished"}
        if "fetch_started_at" in closed:
            result["fetch_started_at"] = closed["fetch_started_at"]
        return result
    if command == "begin":
        _check(record is batch, "review cards cannot be resumed; draft retained locally")
        retry = payload.get("retry") is True
        _check(
            record["status"] == ("refused" if retry else "ready"),
            "delivery is not ready; inspect its status before retrying",
        )
        return _start_attempt(record)
    _check(
        record["status"] == "uncertain" and record["attempt_id"] == payload.get("attempt_id"),
        "no matching unresolved delivery attempt",
    )
    if command == "record":
        is_card = record is not batch
        exact = is_card and record.get("exact_tool_declared") is True
        status, evidence = _receipt(payload, exact_html=exact)
        if is_card and not exact:
            # A v1 attempt could have gone through the legacy formatter.
            status, evidence = "uncertain", None
        if evidence is not None:
            record["receipt" if status == "delivered" else "refusal"] = evidence
    else:
        observed = payload.get("observed")
        _check(
            observed in ("present", "absent"),
            "verify the original card or digest in the chat first",
        )
        record["observation"] = observed
        status = "delivered" if observed == "present" else "refused"
    record["status"] = status
    if command == "record" and record is batch and status == "delivered":
        batch["pass_id"] = uuid4().hex
        result = _batch_result(data, resumed=False)
        del result["resumed"]
        return result
    return _summary(record)


def _diagnostic(exc):
    if isinstance(exc, DeliveryError):
        detail = str(exc)
    else:
        detail = "delivery I/O failed; check the configured state path and its permissions"
    print(f"youtube-comment-delivery: {detail}", file=sys.stderr)
    return 2


def main():
    parser = argparse.ArgumentParser(description=(__doc__ or "").split("\n", 1)[0])
    parser.add_argument(
        "command",
        choices=("status", "inspect", "stage-and-begin", "begin", "record", "resolve", "finish"),
    )
    args = parser.parse_args()
    try:
        try:
            payload = {} if args.command == "status" else json.load(sys.stdin)
        except (ValueError, RecursionError) as exc:
            raise DeliveryError("invalid JSON; pass one JSON object on stdin") from exc
        _check(isinstance(payload, dict), "invalid JSON input; pass one JSON object on stdin")
        with _state(Path(os.environ.get("YOUTUBE_COMMENT_CHECK_CURSOR", CURSOR))) as data:
            output = _command(data, args.command, payload)
        print(json.dumps(output))
        return 0
    except (DeliveryError, OSError) as exc:
        return _diagnostic(exc)


if __name__ == "__main__":
    sys.exit(main())
