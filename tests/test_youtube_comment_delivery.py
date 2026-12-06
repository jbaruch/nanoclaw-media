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
REVIEW = {"target": TARGET, "reviewed_draft": DRAFT}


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

    def prepare(self):
        # Use the real opt-in entrypoint, changing only the native fetch subprocess.
        code = (
            "import runpy, sys; "
            "path, fixture = sys.argv[1:3]; "
            "sys.path.insert(0, str(__import__('pathlib').Path(path).parent)); "
            "ns = runpy.run_path(path); "
            "ns['main'].__globals__['build_fetch_command'] = "
            "lambda _: (sys.executable, fixture); "
            "sys.argv = [path, '--prepare-delivery']; "
            "sys.exit(ns['main']())"
        )
        return self.run(
            ["-c", code, SCRIPTS / "prepare-youtube-comment-message.py", self.fetch_script]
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

    def stage(self, digest):
        return self.call("stage", id=digest["id"], review=REVIEW)

    def finish(self, digest):
        assert self.call("finish", id=digest["id"]) == {"status": "finished"}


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
    assert queue.receipt(digest)["status"] == "delivered"
    assert output(queue.prepare())["review_candidates"] == [{**TARGET, "source_text": SOURCE}]


def test_confirmed_digest_and_staged_draft_survive_restart_before_cursor_stamp(queue):
    digest = queue.start_digest()
    # Host renders unpinned success as one text block without isError.
    envelope = {"content": [{"type": "text", "text": "Message sent."}]}
    assert queue.receipt(digest, envelope["content"][0]["text"])["status"] == "delivered"

    # Even if a fresh fetch would fail, a saved batch still opens for review.
    queue.fetch_script.unlink()
    saved = output(queue.prepare())
    assert saved["resumed"] is True
    assert saved["id"] == digest["id"]
    assert saved["status"] == "delivered"
    rejected(queue.invoke("begin", id=digest["id"]), "not ready")

    wrong_target = {**TARGET, "comment_id": "thread-not-comment"}
    assert queue.call("stage", id=digest["id"], review={**REVIEW, "target": wrong_target}) is None
    card = queue.stage(digest)
    assert card["status"] == "ready"
    assert queue.stage(digest) is None
    assert output(queue.prepare())["review_candidates"] == []
    queue.finish(digest)

    assert not queue.cursor.exists()
    queue.comments((TARGET["comment_id"], SOURCE))
    assert output(queue.prepare()) is None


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
    queue.receipt(digest)
    queue.stage(digest)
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
    queue.receipt(digest)
    card = queue.stage(digest)
    first = queue.call("begin", id=card["id"])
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
    rejected(queue.invoke("begin", id=card["id"]), "not ready")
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
    queue.receipt(digest)
    card = queue.stage(digest)
    attempt = queue.call("begin", id=card["id"])
    assert queue.receipt(attempt, "Message sent.", is_error=True)["status"] == "uncertain"
    queue.finish(digest)
    rejected(queue.invoke("begin", id=card["id"], retry=True), "not ready")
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


def test_legacy_card_keeps_draft_without_releasing_payload(queue):
    digest = queue.start_digest()
    queue.receipt(digest)
    card = queue.stage(digest)
    legacy = json.loads(queue.delivery.read_text())
    del legacy["cards"][card["id"]]["args"]["exact_html"]
    queue.delivery.write_text(json.dumps(legacy))
    rejected(queue.invoke("begin", id=card["id"]), "draft retained locally")
    queue.finish(digest)
    CURSOR_STAMP.stamp(queue.cursor, datetime(2026, 12, 6, 12, tzinfo=UTC))
    queue.comments()
    assert output(queue.prepare()) is None
    assert queue.call("status")["cards"] == [card]
    saved = queue.call("inspect", id=card["id"])
    assert saved["target"] == TARGET
    assert saved["reviewed_draft"] == DRAFT
    assert "attempt_id" not in saved
    assert queue.delivery.stat().st_mode & 0o777 == 0o600
    rejected(queue.invoke("begin", id=card["id"]), "draft retained locally")
    assert queue.call("inspect", id=card["id"]) == saved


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
    queue.receipt(digest)
    card = queue.stage(digest)
    attempt = queue.call("begin", id=card["id"])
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
