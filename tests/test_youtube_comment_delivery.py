import html
import json
import re
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from conftest import REPO_ROOT, _load

SCRIPTS = REPO_ROOT / "skills/youtube-comment-check/scripts"
CURSOR_STAMP = _load("delivery_cursor_stamp", str(SCRIPTS / "stamp-cursor.py"))
TARGET = {
    "channel_id": "UCZ8-VX2SiAIBE7guw7NG-Sg",
    "video_id": "dQw4w9WgXcQ",
    "comment_id": "Ugx_Example-2",
}
SOURCE = "Where’s the example?"
DRAFT = "  Use **example** and `x`.  "
FETCH_START = "2026-05-02T12:00:00Z"
REVIEW = {"target": TARGET, "reviewed_draft": DRAFT}
EXACT_TOOL = {
    "name": "mcp__nanoclaw__send_message",
    "inputSchema": {"properties": {"exact_html": {"type": "boolean"}}},
}


class Workflow:
    def __init__(self, tmp_path, monkeypatch):
        self.cursor = tmp_path / "cursor.json"
        self.delivery = self.cursor.with_suffix(".json.delivery")
        self.fetch_script = tmp_path / "fetch.py"
        monkeypatch.setenv("YOUTUBE_COMMENT_CHECK_CURSOR", str(self.cursor))

    def comments(self, *comments):
        video = TARGET["video_id"]
        fixture = {
            "comment_count": len(comments),
            "videos": [
                {
                    "id": video,
                    "title": "Talk",
                    "url": f"https://www.youtube.com/watch?v={video}",
                    "comments": [
                        {
                            "id": cid,
                            "thread_id": "thread-not-comment",
                            "text": text,
                            "author": "Pat",
                        }
                        for cid, text in comments
                    ],
                }
            ],
        }
        self.fetch_script.write_text(f"print({json.dumps(fixture)!r})\n")

    def prepare(self, *, started_at=FETCH_START, include_empty_watermark=False):
        # Use the real opt-in entrypoint with a fixed clock and fake provider.
        code = (
            "import runpy, sys; "
            "path, fixture, start, *flags = sys.argv[1:]; "
            "sys.path.insert(0, str(__import__('pathlib').Path(path).parent)); "
            "import youtube_comment_delivery as delivery; "
            "delivery._fetch_start = lambda: start; "
            "ns = runpy.run_path(path); "
            "ns['main'].__globals__['build_fetch_command'] = "
            "lambda cursor: (sys.executable, fixture, cursor); "
            "sys.argv = [path, '--prepare-delivery', *flags]; "
            "sys.exit(ns['main']())"
        )
        args = ["-c", code, SCRIPTS / "prepare-youtube-comment-message.py", self.fetch_script]
        return self.run(
            [*args, started_at, *(["--include-empty-watermark"] if include_empty_watermark else [])]
        )

    def invoke(self, command, **payload):
        return self.run([SCRIPTS / "youtube_comment_delivery.py", command], payload)

    @staticmethod
    def run(args, payload=None):
        return subprocess.run(
            [sys.executable, *args],
            input=json.dumps(payload),
            text=True,
            capture_output=True,
            timeout=10,
            check=False,
        )

    def call(self, command, **payload):
        return output(self.invoke(command, **payload))

    def receipt(self, attempt, text="Message sent.", **flags):
        return self.call(
            "record",
            id=attempt["id"],
            attempt_id=attempt["attempt_id"],
            text=text,
            **flags,
        )

    def start_digest(self):
        return self.call("begin", id=output(self.prepare())["id"])

    def stage(self, digest, tool=None, review=REVIEW):
        return self.call(
            "stage-and-begin", id=digest["id"], pass_id=digest["pass_id"], review=review, tool=tool
        )

    def finish(self, digest):
        finished = self.call("finish", id=digest["id"])
        assert finished["status"] == "finished"
        return finished


@pytest.fixture
def queue(tmp_path, monkeypatch):
    workflow = Workflow(tmp_path, monkeypatch)
    workflow.comments((TARGET["comment_id"], SOURCE))
    return workflow


def output(proc):
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout)


def rejected(proc, diagnostic):
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert diagnostic in proc.stderr
    assert DRAFT not in proc.stderr and SOURCE not in proc.stderr


def test_short_question_is_digest_data_not_a_main_chat_question(queue):
    digest = queue.start_digest()
    args = digest["args"]
    assert set(args) == {"text"}  # No misleading open_question or buttons.
    assert f"Pat: {SOURCE}" in args["text"]
    # Model the host's last-line question guard, including HTML stripping.
    last_line = re.sub(r"<[^>]*>", "", args["text"].splitlines()[-1]).strip()
    assert not re.search(r"""\?["'»”)\]]*$""", last_line)
    receipt = queue.receipt(digest)
    assert receipt["status"] == "delivered"
    assert receipt["pass_id"]
    assert receipt["review_candidates"] == [{**TARGET, "source_text": SOURCE}]


def test_confirmed_digest_and_staged_draft_survive_restart_before_cursor_stamp(queue):
    digest = queue.start_digest()
    # Host renders unpinned success as one text block without isError.
    envelope = {"content": [{"type": "text", "text": "Message sent."}]}
    assert queue.receipt(digest, envelope["content"][0]["text"])["status"] == "delivered"

    # Even if a fresh fetch would fail, a saved batch still opens for review.
    queue.fetch_script.unlink()
    saved = output(queue.prepare(started_at="2026-05-03T12:00:00Z"))
    assert saved["resumed"] is True
    assert saved["id"] == digest["id"]
    assert saved["status"] == "delivered"
    rejected(queue.invoke("begin", id=digest["id"]), "not ready")

    wrong_target = {**TARGET, "comment_id": "thread-not-comment"}
    assert queue.stage(saved, review={**REVIEW, "target": wrong_target}) is None
    card = queue.stage(saved)
    assert card["status"] == "local_only"
    assert queue.stage(saved, tool=EXACT_TOOL) is None
    assert output(queue.prepare())["review_candidates"] == []
    assert queue.finish(digest)["fetch_started_at"] == FETCH_START

    assert not queue.cursor.exists()
    queue.comments((TARGET["comment_id"], SOURCE))
    assert output(queue.prepare()) is None


def test_comment_between_fetch_and_review_completion_is_seen_next_run(queue):
    first = queue.start_digest()
    rejected(queue.invoke("finish", id=first["id"]), "digest not acknowledged")
    review = queue.receipt(first)
    queue.stage(review)
    assert not queue.cursor.exists()

    # The new comment (12:00:30) was not present in the first fetch. At the
    # next poll, a window anchored at completion (12:05) rounds to 7 days
    # and excludes it. The fetch-start anchor rounds to 8 days and includes it.
    next_start = "2026-05-09T12:01:00Z"
    queue.fetch_script.write_text(
        "import os, runpy, sys\n"
        "from datetime import datetime\n"
        f"ns = runpy.run_path({str(SCRIPTS / 'fetch-youtube-comments.py')!r})\n"
        "main = ns['main']\n"
        "os.environ['YOUTUBE_API_KEY'] = 'fixture-only'\n"
        f"main.__globals__['_utcnow'] = lambda: datetime.fromisoformat({next_start!r})\n"
        "thread = {'snippet': {'topLevelComment': {'id': 'late-comment', 'snippet': {\n"
        f"    'videoId': {TARGET['video_id']!r}, 'publishedAt': '2026-05-02T12:00:30Z',\n"
        "    'textOriginal': 'New fixture comment', 'authorDisplayName': 'Test'}}}}\n"
        "main.__globals__['_get'] = lambda endpoint, *_: (\n"
        "    {'items': [thread]} if endpoint == 'commentThreads' else {'items': []})\n"
        f"sys.exit(main(['--channel-id', {TARGET['channel_id']!r}, '--cursor', sys.argv[1]]))\n"
    )
    completed_at = datetime(2026, 5, 2, 12, 5, tzinfo=UTC)
    finished = queue.finish(first)
    assert not queue.cursor.exists()
    stamp = CURSOR_STAMP.stamp(
        queue.cursor, completed_at, fetch_started_at=finished["fetch_started_at"]
    )
    assert stamp["last_run"] == "2026-05-02T12:05:00Z"
    assert stamp["fetch_started_at"] == FETCH_START
    second = output(queue.prepare(started_at=next_start, include_empty_watermark=True))
    assert second["status"] == "ready"
    assert second["id"] != first["id"]
    assert "New fixture comment" in queue.call("begin", id=second["id"])["args"]["text"]


def test_empty_fetch_only_exposes_watermark_on_opt_in(queue):
    queue.comments()
    assert output(queue.prepare()) is None
    assert output(queue.prepare(include_empty_watermark=True)) == {"fetch_started_at": FETCH_START}
    assert not queue.cursor.exists() and not queue.delivery.exists()


def test_v2_acknowledged_batch_closes_without_inventing_watermark(queue):
    digest = queue.receipt(queue.start_digest())
    old_state = json.loads(queue.delivery.read_text())
    old_state["schema_version"] = 2
    del old_state["batch"]["fetch_started_at"]
    queue.delivery.write_text(json.dumps(old_state))

    resumed = output(queue.prepare(include_empty_watermark=True))
    assert resumed["resumed"] is True and resumed["status"] == "delivered"
    assert queue.finish(digest) == {"status": "finished"}
    saved = queue.call("inspect", id=digest["id"])
    assert saved["receipt"] == "Message sent."
    assert "fetch_started_at" not in saved
    assert not queue.cursor.exists()


@pytest.mark.parametrize(
    ("body", "flags", "status"),
    [
        ("Message sent.", {"is_error": False}, "delivered"),
        ("Message sent.", {"is_error": True}, "uncertain"),
        ("Message sent.", {"is_error": None}, "uncertain"),
        ("Message sent.", {"is_error": 0}, "uncertain"),
        ("Message sent.", {"is_error": "false"}, "uncertain"),
        ("Message sent.\n", {}, "uncertain"),
        ("Message sent and pinned.", {}, "uncertain"),
        (None, {}, "uncertain"),
        ("Error: Message refused: this group cannot send to that chat.", {}, "uncertain"),
        (
            "Error: Message refused: this group cannot send to that chat.",
            {"is_error": True},
            "refused",
        ),
    ],
)
def test_receipt_requires_exact_ack_and_valid_error_flag(queue, body, flags, status):
    digest = queue.start_digest()
    assert queue.receipt(digest, body, **flags)["status"] == status
    saved = queue.call("inspect", id=digest["id"])
    assert saved.get("receipt") == ("Message sent." if status == "delivered" else None)


def test_rounded_fetch_overlap_does_not_redraft_or_resend_old_comments(queue):
    digest = queue.start_digest()
    review_pass = queue.receipt(digest)
    queue.stage(review_pass)
    queue.finish(digest)
    CURSOR_STAMP.stamp(queue.cursor, datetime(2026, 12, 6, 12, tzinfo=UTC))

    old_id = TARGET["comment_id"]
    similar_id = old_id.lower()
    # Same ID in a rounded lookback, a distinct case-sensitive native ID,
    # and a duplicated result for the new comment in the fetch.
    queue.comments((old_id, SOURCE), (similar_id, "New."), (similar_id, "New."))
    batch = output(queue.prepare())
    assert batch["resumed"] is False
    digest = queue.call("begin", id=batch["id"])
    assert SOURCE not in digest["args"]["text"]
    assert digest["args"]["text"].count("New.") == 1
    queue.receipt(digest)
    assert output(queue.prepare())["review_candidates"] == [
        {**TARGET, "comment_id": similar_id, "source_text": "New."}
    ]


def test_refused_exact_card_outlives_cursor_but_cannot_be_retried(queue):
    digest = queue.start_digest()
    review_pass = queue.receipt(digest)
    card = first = queue.stage(review_pass, EXACT_TOOL)
    refusal = "Exact HTML refused before queuing. Shorten the review card and retry."
    assert queue.receipt(first, refusal, is_error=True)["status"] == "refused"
    queue.finish(digest)
    CURSOR_STAMP.stamp(queue.cursor, datetime(2026, 12, 6, 12, tzinfo=UTC))
    queue.comments()
    assert output(queue.prepare()) is None
    saved = queue.call("inspect", id=card["id"])
    assert saved["target"] == TARGET
    assert saved["reviewed_draft"] == DRAFT
    assert "lc=Ugx_Example-2" in saved["args"]["text"]
    assert saved["refusal"] == refusal
    rejected(queue.invoke("begin", id=card["id"]), "cannot be resumed")
    rejected(queue.invoke("begin", id=card["id"], retry=True), "draft retained locally")
    assert queue.call("inspect", id=card["id"]) == saved
    rejected(
        queue.invoke(
            "record",
            id=card["id"],
            attempt_id=first["attempt_id"],
            text="Message sent.",
            is_error=False,
        ),
        "no matching unresolved",
    )


@pytest.mark.parametrize("observed", ["present", "absent"])
def test_crash_or_timeout_before_digest_receipt_needs_check_before_resend(queue, observed):
    digest = queue.start_digest()
    # Crash after begin, before a tool outcome could be persisted.
    assert output(queue.prepare())["status"] == "uncertain"
    assert (
        queue.receipt(digest, "Message delivery could not be confirmed.", is_error=True)["status"]
        == "uncertain"
    )
    rejected(queue.invoke("begin", id=digest["id"], retry=True), "not ready")
    rejected(queue.invoke("finish", id=digest["id"]), "digest not acknowledged")
    assert not queue.cursor.exists()
    outcome = queue.call(
        "resolve", id=digest["id"], attempt_id=digest["attempt_id"], observed=observed
    )
    if observed == "present":
        assert outcome["status"] == "delivered"
        rejected(queue.invoke("begin", id=digest["id"], retry=True), "not ready")
    else:
        assert outcome["status"] == "refused"
        second = queue.call("begin", id=digest["id"], retry=True)
        assert second["args"] == digest["args"]
        queue.receipt(second)
    queue.finish(digest)


def test_unknown_card_result_does_not_block_digest_or_allow_card_replay(queue):
    digest = queue.start_digest()
    review_pass = queue.receipt(digest)
    card = attempt = queue.stage(review_pass, EXACT_TOOL)
    assert queue.receipt(attempt, "Message sent.", is_error=True)["status"] == "uncertain"
    queue.finish(digest)
    rejected(queue.invoke("begin", id=card["id"], retry=True), "cannot be resumed")
    assert queue.call("status") == {
        "digest": None,
        "cards": [
            {
                "id": card["id"],
                "target": TARGET,
                "status": "uncertain",
                "attempt_id": attempt["attempt_id"],
                "attempted_at": attempt["attempted_at"],
            }
        ],
    }


@pytest.mark.parametrize(
    "tool",
    [
        None,
        {"name": EXACT_TOOL["name"], "inputSchema": {"properties": {"text": {"type": "string"}}}},
        {
            "name": EXACT_TOOL["name"],
            "inputSchema": {"properties": {"exact_html": {"type": "string"}}},
        },
        {**EXACT_TOOL, "name": "another_tool"},
    ],
)
def test_missing_exact_capability_saves_local_only_without_releasing_args(queue, tool):
    digest = queue.start_digest()
    review_pass = queue.receipt(digest)
    card = queue.stage(review_pass, tool)
    assert card["status"] == "local_only"
    assert "args" not in card and "attempt_id" not in card
    # A generic success from an old runner cannot acknowledge an unreleased draft.
    rejected(
        queue.invoke("record", id=card["id"], text="Message sent."),
        "no matching unresolved",
    )
    assert queue.stage(review_pass, EXACT_TOOL) is None
    queue.finish(digest)
    assert queue.call("status")["cards"] == [card]
    saved = queue.call("inspect", id=card["id"])
    assert saved["target"] == TARGET
    assert saved["reviewed_draft"] == DRAFT
    assert "attempt_id" not in saved
    assert queue.delivery.stat().st_mode & 0o777 == 0o600
    rejected(queue.invoke("begin", id=card["id"]), "draft retained locally")
    assert queue.call("inspect", id=card["id"]) == saved


def test_legacy_ready_exact_card_is_retired_even_without_an_active_digest(queue):
    queue.delivery.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "batch": None,
                "reported_ids": [TARGET["comment_id"]],
                "cards": {
                    "legacy": {
                        "id": "legacy",
                        "status": "ready",
                        "args": {"text": DRAFT, "exact_html": True},
                        "target": TARGET,
                        "reviewed_draft": DRAFT,
                    }
                },
            }
        )
    )
    rejected(queue.invoke("begin", id="legacy"), "draft retained locally")
    saved = queue.call("inspect", id="legacy")
    assert saved["status"] == "local_only"
    assert saved["reviewed_draft"] == DRAFT
    assert "attempt_id" not in saved
    assert json.loads(queue.delivery.read_text())["schema_version"] == 3


def test_legacy_in_flight_card_needs_manual_observation(queue):
    queue.delivery.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "batch": None,
                "reported_ids": [TARGET["comment_id"]],
                "cards": {
                    "legacy": {
                        "id": "legacy",
                        "status": "uncertain",
                        "attempt_id": "old-attempt",
                        "attempted_at": "2026-12-05T12:00:00+00:00",
                        "args": {"text": DRAFT, "exact_html": True},
                        "target": TARGET,
                        "reviewed_draft": DRAFT,
                    }
                },
            }
        )
    )
    attempt = {"id": "legacy", "attempt_id": "old-attempt"}
    assert queue.receipt(attempt)["status"] == "uncertain"
    assert queue.call("resolve", **attempt, observed="present")["status"] == "delivered"
    saved = queue.call("inspect", id="legacy")
    assert saved["observation"] == "present"
    assert "receipt" not in saved


@pytest.mark.parametrize("command", ["stage-and-begin", "finish"])
def test_failed_journal_write_does_not_release_output(queue, monkeypatch, capsys, command):
    review_pass = queue.receipt(queue.start_digest())
    before = queue.delivery.read_bytes()
    monkeypatch.syspath_prepend(str(SCRIPTS))
    delivery = _load("test_delivery_write_failure", str(SCRIPTS / "youtube_comment_delivery.py"))

    def fail(*_):
        raise OSError(f"synthetic write failure at {queue.delivery}")

    monkeypatch.setattr(delivery, "_write", fail)
    monkeypatch.setattr(sys, "argv", ["youtube_comment_delivery.py", command])
    monkeypatch.setattr(
        delivery.json,
        "load",
        lambda _: {
            "id": review_pass["id"],
            "pass_id": review_pass["pass_id"],
            "review": REVIEW,
            "tool": EXACT_TOOL,
        },
    )
    assert delivery.main() == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "check the configured state path and its permissions" in captured.err
    assert str(queue.delivery) not in captured.err
    assert DRAFT not in captured.err
    assert queue.delivery.read_bytes() == before


def test_stale_review_pass_is_invalid_on_reopen_and_finish(queue):
    digest = queue.start_digest()
    first = queue.receipt(digest)
    second = output(queue.prepare())
    assert second["pass_id"] != first["pass_id"]
    payload = {"id": digest["id"], "review": REVIEW, "tool": EXACT_TOOL}
    rejected(queue.invoke("stage-and-begin", **payload, pass_id=first["pass_id"]), "active pass")
    assert queue.call("status")["cards"] == []
    queue.finish(digest)
    rejected(
        queue.invoke("stage-and-begin", **payload, pass_id=second["pass_id"]),
        "current acknowledged digest",
    )
    assert queue.call("status")["cards"] == []


@pytest.mark.parametrize(
    ("result", "status"),
    [
        ({"text": "Message sent."}, "delivered"),
        (
            {
                "text": "Error: Exact HTML refused. Use an owner-answer review card in private "
                "Main without sender, pin, topic, reply or internal tags.",
                "is_error": True,
            },
            "refused",
        ),
        (
            {
                "text": "Error: Exact HTML refused. Use only enabled owner.answer.v1 buttons "
                "in private Main and keep the draft unsent if unavailable.",
                "is_error": True,
            },
            "refused",
        ),
        (
            {
                "text": "Exact HTML refused before queuing. Shorten the review card and retry.",
                "is_error": "true",
            },
            "uncertain",
        ),
        (
            {
                "text": "Exact HTML delivery could not be confirmed. Verify the host supports "
                "exact HTML and check the private chat before retrying. "
                "Do not resend as a regular message.",
                "is_error": True,
            },
            "uncertain",
        ),
        (
            {
                "text": (
                    "Error: Message delivery could not be confirmed. "
                    "Check the chat before retrying."
                ),
                "is_error": True,
            },
            "uncertain",
        ),
        ({"text": "Unknown argument: exact_html", "is_error": True}, "uncertain"),
        (
            {"text": "Error: Exact HTML refused. Unknown transport status.", "is_error": True},
            "uncertain",
        ),
        ({}, "uncertain"),
    ],
)
def test_exact_card_handoff_and_bound_receipts(queue, result, status):
    digest = queue.start_digest()
    review_pass = queue.receipt(digest)
    card = attempt = queue.stage(review_pass, EXACT_TOOL)
    assert attempt["status"] == "uncertain"
    args = attempt["args"]
    assert set(args) == {"text", "buttons", "exact_html"}
    assert args["exact_html"] is True
    body = args["text"].split("<blockquote>")[1].removesuffix("</blockquote>")
    assert html.unescape(body) == DRAFT
    assert [(b["label"], b["action"]) for b in args["buttons"][0]] == [
        ("Review draft", "owner.answer.v1"),
        ("Skip", "owner.answer.v1"),
    ]
    saved = queue.call("inspect", id=card["id"])
    assert saved["args"] == args
    assert saved["attempt_id"] == attempt["attempt_id"]
    for wrong_attempt in (digest["attempt_id"], None):
        rejected(
            queue.invoke("record", id=card["id"], attempt_id=wrong_attempt, **result),
            "no matching unresolved",
        )
    assert queue.call("inspect", id=card["id"]) == saved
    assert (
        queue.call("record", id=card["id"], attempt_id=attempt["attempt_id"], **result)["status"]
        == status
    )
    for retry in (False, True):
        rejected(queue.invoke("begin", id=card["id"], retry=retry), "delivery")
    assert output(queue.prepare())["review_candidates"] == []
    queue.finish(digest)
    saved = queue.call("inspect", id=card["id"])
    assert saved["status"] == status
    assert saved["args"] == args
    assert saved["reviewed_draft"] == DRAFT
    assert saved["attempt_id"] == attempt["attempt_id"]
    if status == "delivered":
        assert saved["receipt"] == "Message sent."
    digest_record = queue.call("inspect", id=digest["id"])
    assert digest_record["attempt_id"] == digest["attempt_id"]
    assert digest_record["receipt"] == "Message sent."
    assert "candidates" not in digest_record
    rejected(queue.invoke("begin", id=card["id"]), "cannot be resumed")


def test_manual_card_observation_after_close_is_not_a_transport_receipt(queue):
    digest = queue.start_digest()
    review_pass = queue.receipt(digest)
    card = queue.stage(review_pass, EXACT_TOOL)
    queue.finish(digest)
    queue.call("resolve", id=card["id"], attempt_id=card["attempt_id"], observed="present")
    saved = queue.call("inspect", id=card["id"])
    assert saved["status"] == "delivered"
    assert saved["observation"] == "present"
    assert "receipt" not in saved


@pytest.mark.parametrize("stdin", [f'{{"comment":"{SOURCE}"', f'["{SOURCE}"]'])
def test_invalid_helper_json_has_no_effect(queue, stdin):
    proc = subprocess.run(
        [sys.executable, SCRIPTS / "youtube_comment_delivery.py", "stage-and-begin"],
        input=stdin,
        text=True,
        capture_output=True,
        check=False,
    )
    rejected(proc, "invalid JSON")
    assert "pass one JSON object on stdin" in proc.stderr
    assert not queue.delivery.exists()


def test_delivery_read_io_has_action_without_disclosing_path(queue):
    queue.delivery.mkdir()
    proc = queue.prepare()
    rejected(proc, "delivery I/O failed; check the configured state path and its permissions")
    assert str(queue.delivery) not in proc.stderr
    assert not queue.cursor.exists()


def test_invalid_state_path_has_actionable_diagnostic(queue, monkeypatch):
    monkeypatch.setenv("YOUTUBE_COMMENT_CHECK_CURSOR", "")
    rejected(queue.invoke("status"), "set YOUTUBE_COMMENT_CHECK_CURSOR to a cursor file path")


def test_corrupt_delivery_state_fails_closed(queue):
    path = Path(str(queue.cursor) + ".delivery")
    path.write_text('{"schema_version": 0}')
    rejected(queue.prepare(), "inspect it before retrying")
    assert path.read_text() == '{"schema_version": 0}'
    assert not queue.cursor.exists()


def test_delivery_prepare_requires_native_comment_id(queue):
    queue.comments(("", SOURCE))
    rejected(queue.prepare(), "invalid native IDs")
    assert queue.call("status") == {"digest": None, "cards": []}
