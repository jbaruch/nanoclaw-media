"""Exercise the uploader's HTTP requests against a local OneCLI/API fixture."""

import http.client
import importlib.util
import json
import urllib.request
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from threading import Thread
from urllib.parse import parse_qs, urlsplit

import pytest

SCRIPT = (
    Path(__file__).resolve().parents[1] / "skills/youtube-upload/scripts/upload-youtube-short.py"
)
HOST = "www.googleapis.com"
UPLOAD = "/upload/youtube/v3/videos"
SESSION_PATH = f"{UPLOAD}?uploadType=resumable&upload_id=fixture-session&part=snippet,status"
SESSION = f"https://{HOST}{SESSION_PATH}"
VIDEO = b"fixture video bytes"
THUMB = b"fixture thumbnail bytes"
ID = "fixture-id"
PUBLISH_AT = "2020-01-02T13:00:00Z"
PRIVATE = {"privacyStatus": "private", "publishAt": PUBLISH_AT}


@pytest.fixture
def cli(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("upload_youtube_short", SCRIPT)
    assert spec and spec.loader
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)

    class FrozenDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2020, 1, 1, tzinfo=UTC).astimezone(tz)

    monkeypatch.setattr(script, "datetime", FrozenDateTime)
    monkeypatch.setattr(script, "sleep", lambda seconds: None)
    monkeypatch.setattr(script, "RECEIPT_DIR", tmp_path / "receipts")
    video = tmp_path / "fixture.mp4"
    video.write_bytes(VIDEO)
    thumb = tmp_path / "fixture.jpg"
    thumb.write_bytes(THUMB)
    args = [
        "--video",
        str(video),
        "--thumbnail",
        str(thumb),
        "--title",
        "A Short & a question?",
        "--description",
        "First line\nSecond line",
        "--tag",
        "includes, comma",
        "--tag",
        "two words",
        "--publish-at",
        "2020-01-02T07:00:00-06:00",
    ]
    return script.main, args


@pytest.fixture
def gateway(monkeypatch):
    replies = []
    calls = []

    class Gateway(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_CONNECT(self):
            assert self.path == f"{HOST}:443"
            assert self.headers["Proxy-Authorization"].startswith("Basic ")
            self.send_response_only(200)
            self.end_headers()

        def serve_api(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", "0")))
            calls.append((self.command, self.path, body, self.headers))
            if not replies:
                self.send_error(500, "Unexpected fixture request")
                return
            reply = replies.pop(0)
            if reply is None:
                # An upload may have completed even when the response is lost.
                self.close_connection = True
                return
            status, headers, data = reply
            self.send_response_only(status)
            for name, value in headers.items():
                self.send_header(name, value)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        do_POST = do_PUT = do_GET = serve_api

    with HTTPServer(("127.0.0.1", 0), Gateway) as server:
        # Replace only TLS framing. urllib still performs CONNECT, sends real HTTP
        # requests, handles HTTP status/redirects and reads loopback responses.
        proxy = f"127.0.0.1:{server.server_port}"

        class FixtureConnection(http.client.HTTPConnection):
            default_port = 443

        def connect_fixture(host, **kwargs):
            assert host == proxy, "Tests must never connect outside the fixture"
            return FixtureConnection(host, timeout=2)

        def https_open(handler, req):
            return handler.do_open(connect_fixture, req)

        monkeypatch.setattr(urllib.request.HTTPSHandler, "https_open", https_open)
        monkeypatch.setenv("https_proxy", f"http://fixture:unused@{proxy}")
        monkeypatch.delenv("NO_PROXY", raising=False)
        monkeypatch.delenv("no_proxy", raising=False)
        thread = Thread(target=lambda: server.serve_forever(poll_interval=0.01), daemon=True)
        thread.start()
        try:
            yield replies, calls
        finally:
            server.shutdown()
            thread.join()


def reply(status=200, data=None, **headers):
    return status, headers, json.dumps(data).encode() if data is not None else b""


def readback(status=PRIVATE, processing="succeeded", video_id=ID):
    return reply(
        data={
            "items": [
                {
                    "id": video_id,
                    "status": status,
                    "processingDetails": {"processingStatus": processing},
                }
            ]
        }
    )


def test_schedules_and_sets_thumbnail_only_after_processing(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.extend(
        [
            reply(Location=SESSION),
            reply(201, {"id": ID, "status": {"privacyStatus": "unlisted"}}),
            readback(processing="processing"),
            readback(status={**PRIVATE, "publishAt": "2020-01-02T13:00:00.000+00:00"}),
            reply(data={"items": [{"default": {"url": "https://fixture.invalid/thumbnail"}}]}),
        ]
    )

    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == {
        "id": ID,
        "privacyStatus": "private",
        "publishAt": "2020-01-02T13:00:00.000+00:00",
    }
    assert [call[0] for call in calls] == ["POST", "PUT", "GET", "GET", "POST"]
    _, path, metadata, headers = calls[0]
    assert path == f"{UPLOAD}?uploadType=resumable&part=snippet,status"
    assert headers["X-Upload-Content-Length"] == str(len(VIDEO))
    assert headers["X-Upload-Content-Type"] == "application/octet-stream"
    assert json.loads(metadata) == {
        "snippet": {
            "title": "A Short & a question?",
            "description": "First line\nSecond line",
            "tags": ["includes, comma", "two words"],
            "categoryId": "22",
        },
        "status": {**PRIVATE, "selfDeclaredMadeForKids": False},
    }
    assert calls[1][1:3] == (SESSION_PATH, VIDEO)
    assert calls[1][3]["Content-Length"] == str(len(VIDEO))
    for _, path, body, _ in calls[2:4]:
        assert urlsplit(path).path == "/youtube/v3/videos"
        assert set(parse_qs(urlsplit(path).query)["part"][0].split(",")) == {
            "status",
            "processingDetails",
        }
        assert parse_qs(urlsplit(path).query)["id"] == [ID]
        assert not body
    _, path, thumb, headers = calls[4]
    assert path == f"/upload/youtube/v3/thumbnails/set?uploadType=media&videoId={ID}"
    assert thumb == THUMB and headers["Content-Type"] == "image/jpeg"
    for _, _, _, headers in calls:
        assert headers["Authorization"] == "Bearer onecli-managed"
        assert "Proxy-Authorization" not in headers
    assert not replies


@pytest.mark.parametrize(
    "location",
    [
        None,
        f"http://{HOST}{SESSION_PATH}",
        f"https://{HOST}.fixture.invalid{SESSION_PATH}",
        f"https://{HOST}:8443{SESSION_PATH}",
        f"https://fixture-user@{HOST}{SESSION_PATH}",
        f"https://{HOST}/youtube/v3/videos?upload_id=fixture-session",
        f"https://{HOST}/upload/youtube/v3/%76ideos?upload_id=fixture-session",
        f"https://{HOST}{UPLOAD}?upload_id=",
        SESSION + "&upload_id=another",
        SESSION + "#fragment",
        "/upload/youtube/v3/videos?upload_id=fixture-session",
    ],
)
def test_refuses_unsafe_session_before_sending_bytes(cli, gateway, capsys, location):
    main, args = cli
    replies, calls = gateway
    replies.append(reply(Location=location) if location else reply())
    assert main(args) == 1
    out = capsys.readouterr()
    assert "unsafe upload session URL" in json.loads(out.out)["error"]
    assert "fixture-session" not in out.out + out.err
    assert [call[0] for call in calls] == ["POST"]
    assert VIDEO not in calls[0][2]


@pytest.mark.parametrize(
    "recovery",
    [
        [reply(308, Range="bytes=0-3")],
        [reply(503), reply(308, Range="bytes=0-3")],
        [reply(308, Range="bytes=0-3", **{"Retry-After": "10"})],
    ],
    ids=["partial", "probe-partial", "partial-with-delay"],
)
def test_resumes_only_unacknowledged_bytes_in_the_same_session(cli, gateway, recovery):
    main, args = cli
    replies, calls = gateway
    replies.extend(
        [
            reply(Location=SESSION),
            *recovery,
            reply(201, {"id": ID}),
            readback(),
            reply(data={"items": [{"default": {"url": "https://fixture.invalid/thumbnail"}}]}),
        ]
    )
    assert main(args) == 0
    puts = [(path, body, headers) for method, path, body, headers in calls if method == "PUT"]
    assert {path for path, _, _ in puts} == {SESSION_PATH}
    assert puts[0][1] == VIDEO
    if len(recovery) == 2:
        assert puts[1][1] == b"" and puts[1][2]["Content-Range"] == f"bytes */{len(VIDEO)}"
    _, suffix, headers = puts[-1]
    assert suffix == VIDEO[4:]
    assert headers["Content-Range"] == f"bytes 4-{len(VIDEO) - 1}/{len(VIDEO)}"
    assert headers["Content-Length"] == str(len(VIDEO) - 4)


def test_lost_completion_recovers_id_without_replaying_media(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.extend(
        [
            reply(Location=SESSION),
            None,
            reply(201, {"id": ID}),
            readback(),
            reply(data={"items": [{"default": {"url": "https://fixture.invalid/thumbnail"}}]}),
        ]
    )
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out)["id"] == ID
    assert [call[0] for call in calls] == ["POST", "PUT", "PUT", "GET", "POST"]
    assert calls[1][1:3] == (SESSION_PATH, VIDEO)
    assert calls[2][1:3] == (SESSION_PATH, b"")
    assert calls[2][3]["Content-Range"] == f"bytes */{len(VIDEO)}"


def test_does_not_follow_session_creation_redirect(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.append(reply(302, Location=f"https://{HOST}/unexpected"))
    assert main(args) == 1
    assert "HTTP 302" in json.loads(capsys.readouterr().out)["error"]
    assert [call[0] for call in calls] == ["POST"]


@pytest.mark.parametrize(
    "failures",
    [
        [reply(403)],
        [None, None],
        [None, reply(404)],
        [None, reply(308)],
        [reply(308, Range=f"bytes=0-{len(VIDEO) - 1}")],
        [reply(308, Range="bytes=0-3", **{"Retry-After": "121"})],
        [reply(307, Location=SESSION + "&redirected=yes")],
        [reply(201, {"status": PRIVATE})],
    ],
    ids=["denied", "ambiguous", "expired", "no-bytes", "out-of-range", "wait", "redirect", "no-id"],
)
def test_unresolved_upload_never_inserts_again(cli, gateway, capsys, failures):
    main, args = cli
    replies, calls = gateway
    replies.extend([reply(Location=SESSION), *failures])
    assert main(args) == 1
    out = capsys.readouterr()
    result = json.loads(out.out)
    assert "id" not in result
    assert "Check OneCLI approvals and YouTube Studio" in result["error"]
    assert "fixture-session" not in out.out + out.err
    assert [call[0] for call in calls] == ["POST"] + ["PUT"] * len(failures)
    assert all(call[1] == SESSION_PATH for call in calls[1:])
    assert all(not call[2] for call in calls[2:])


@pytest.mark.parametrize(
    ("observed", "reported"),
    [
        ({"privacyStatus": "private"}, {"privacyStatus": "private", "publishAt": None}),
        ({**PRIVATE, "privacyStatus": "unlisted"}, {**PRIVATE, "privacyStatus": "unlisted"}),
        (
            {**PRIVATE, "publishAt": "2020-01-02T12:00:00Z"},
            {**PRIVATE, "publishAt": "2020-01-02T12:00:00Z"},
        ),
    ],
)
def test_insert_success_is_not_schedule_confirmation(cli, gateway, capsys, observed, reported):
    main, args = cli
    replies, calls = gateway
    replies.extend([reply(Location=SESSION), reply(201, {"id": ID}), readback(status=observed)])
    assert main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert result.pop("error").startswith("YouTube did not confirm the requested private schedule.")
    assert result == {"id": ID, **reported}
    assert [call[0] for call in calls] == ["POST", "PUT", "GET"]


@pytest.mark.parametrize(
    ("last_replies", "expected_status"),
    [
        ([readback(video_id="wrong-video")], {}),
        ([readback(processing="failed")], PRIVATE),
        ([readback(processing="processing")] * 13, PRIVATE),
        ([readback(), reply(403)], PRIVATE),
        ([readback(), reply(data={"items": [{}]})], PRIVATE),
    ],
    ids=[
        "wrong-video",
        "processing-failed",
        "processing-pending",
        "thumbnail-denied",
        "thumbnail-not-confirmed",
    ],
)
def test_post_upload_failure_preserves_video_id(
    cli, gateway, capsys, last_replies, expected_status
):
    main, args = cli
    replies, calls = gateway
    replies.extend([reply(Location=SESSION), reply(201, {"id": ID}), *last_replies])
    assert main(args) == 1
    result = json.loads(capsys.readouterr().out)
    assert "Work on the existing video" in result.pop("error")
    assert result == {"id": ID, **expected_status}
    assert sum(call[0] == "PUT" for call in calls) == 1
    assert not replies


@pytest.mark.parametrize("location", [None, HOST], ids=["no-proxy", "proxy-bypass"])
def test_never_bypasses_onecli(cli, gateway, monkeypatch, capsys, location):
    main, args = cli
    _, calls = gateway
    if location:
        monkeypatch.setenv("no_proxy", location)
    else:
        monkeypatch.setenv("https_proxy", "")
        monkeypatch.delenv("HTTPS_PROXY", raising=False)
    assert main(args) == 1
    assert "OneCLI HTTPS proxy is required" in json.loads(capsys.readouterr().out)["error"]
    assert not calls


@pytest.mark.parametrize(
    "time",
    [
        "2019-12-31T23:59:59Z",
        "2020-01-01T00:00:00Z",
        "2020-01-02T13:00:00",
        "2020-01-02T13:00:00+00:99",
        "tomorrow",
    ],
)
def test_rejects_past_or_ambiguous_publish_time_before_network(cli, gateway, time):
    main, args = cli
    _, calls = gateway
    with pytest.raises(SystemExit) as exc:
        main([*args[:-1], time])
    assert exc.value.code == 2
    assert not calls


def test_successful_repeat_reuses_receipt(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.extend(
        [
            reply(Location=SESSION),
            reply(201, {"id": ID}),
            readback(),
            reply(data={"items": [{"default": {"url": "https://fixture.invalid/thumbnail"}}]}),
        ]
    )
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    before = len(calls)
    replies.append(readback())
    assert main(args) == 0
    assert json.loads(capsys.readouterr().out) == first
    assert [method for method, *_ in calls[before:]] == ["GET"]
    replies.append(reply(data={"items": []}))
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["id"] == ID
    assert [method for method, *_ in calls[before:]] == ["GET", "GET"]


def test_ambiguous_repeat_does_not_create_another_session(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.append(reply(502))
    assert main(args) == 1
    capsys.readouterr()
    assert main(args) == 1
    assert "already recorded" in json.loads(capsys.readouterr().out)["error"]
    assert [method for method, *_ in calls] == ["POST"]


def test_malformed_media_redirect_is_not_followed_or_disclosed(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.extend(
        [
            reply(Location=SESSION),
            reply(307, Location="https://[session-marker.invalid/upload"),
        ]
    )
    assert main(args) == 1
    captured = capsys.readouterr()
    assert "session-marker" not in captured.out + captured.err
    assert "HTTP 307" in json.loads(captured.out)["error"]
    assert [method for method, *_ in calls] == ["POST", "PUT"]


def test_malformed_authenticated_proxy_is_not_disclosed(cli, gateway, monkeypatch, capsys):
    main, args = cli
    _, calls = gateway
    monkeypatch.setenv("https_proxy", "https://fixture:proxy-secret-marker@[broken")
    assert main(args) == 1
    captured = capsys.readouterr()
    assert "proxy-secret-marker" not in captured.out + captured.err
    assert "proxy address is invalid" in json.loads(captured.out)["error"]
    assert not calls


def test_pending_receipt_keeps_video_id_after_schedule_time(cli, gateway, capsys, monkeypatch):
    main, args = cli
    replies, calls = gateway
    replies.extend([reply(Location=SESSION), reply(201, {"id": ID}), reply(503)])
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["id"] == ID
    count = len(calls)

    class AfterSchedule(datetime):
        @classmethod
        def now(cls, tz=None):
            return cls(2020, 1, 3, tzinfo=UTC).astimezone(tz)

    monkeypatch.setitem(main.__globals__, "datetime", AfterSchedule)
    assert main(args) == 1
    assert json.loads(capsys.readouterr().out)["id"] == ID
    assert len(calls) == count


def test_rejects_https_proxy_before_connect(cli, gateway, capsys, monkeypatch):
    main, args = cli
    _, calls = gateway
    monkeypatch.setenv("https_proxy", "https://fixture:unused@127.0.0.1:12345")
    assert main(args) == 1
    assert "proxy address is invalid" in json.loads(capsys.readouterr().out)["error"]
    assert not calls


def test_conflicting_retry_headers_do_not_resend(cli, gateway, capsys):
    main, args = cli
    replies, calls = gateway
    replies.extend(
        [
            reply(Location=SESSION),
            (308, {"Range": "bytes=0-3", "Retry-After": "0", "retry-after": "121"}, b""),
        ]
    )
    assert main(args) == 1
    assert "multiple Retry-After" in json.loads(capsys.readouterr().out)["error"]
    assert [method for method, *_ in calls] == ["POST", "PUT"]
