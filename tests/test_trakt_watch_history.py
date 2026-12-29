"""Baseline tests for skills/trakt-watch-history/scripts/trakt-watch-history.py.

Locks down the documented contract per `coding-policy: testing-standards`:

  - Reads NO Trakt credential from the environment — the gateway owns
    them all (client id + OAuth token) and injects them on the wire
  - Trakt requests route through the OneCLI gateway proxy: each `api_get`
    sends `trakt-api-version: 2`, the placeholder `trakt-api-key:
    onecli-managed`, a browser `User-Agent`, and the placeholder
    `Authorization: Bearer onecli-managed`. The gateway overwrites both
    placeholders with the real client id and OAuth token; no Trakt
    credential is read or sent from the container
  - Issues four `api_get` calls in sequence: watched/shows,
    watched/movies, ratings/shows, ratings/movies
  - Episodes-watched per show summed across `seasons[*].episodes`
  - Ratings attached by `slug` to both shows and movies; missing slug
    in ratings → `rating: None`
  - Output is sorted by `last_watched` descending
  - On success the record is written atomically to `TRAKT_HISTORY_OUT`
    AND printed to stdout: `{schema_version, shows, movies, stats:
    {total_shows, total_movies, rated}, fetched_at}`
  - Failure modes (all hit the `fail()` → JSON error + exit 1
    contract, leaving any existing record untouched):
      * `urllib.error.HTTPError` → `Trakt API <path> returned HTTP
        <code>: <preview>` (preview bounded to `ERROR_PREVIEW_BYTES`);
        401/403 add a gateway-reconnect hint
      * `urllib.error.URLError` with `TimeoutError` reason →
        `timed out after <N>s`
      * `urllib.error.URLError` other → `network error: <reason>`
      * bare `TimeoutError` (defensive fallback) → `timed out after
        <N>s (bare TimeoutError)`
      * `JSONDecodeError` on a non-JSON response → preview from raw
        bytes (consistent byte-bound across paths)

Tests freeze `module.datetime` (now() returning a fixed UTC instant)
so `fetched_at` is deterministic, patch `urllib.request.urlopen` to
drive each API path / failure branch without real network I/O, and
point `TRAKT_HISTORY_OUT` at a tmp file so the atomic write lands in a
scratch directory.
"""

import io
import json
import urllib.error
from datetime import UTC, datetime
from email.message import Message

_FROZEN_NOW = datetime(2026, 4, 30, 12, 0, 0, tzinfo=UTC)


def _make_frozen_datetime(real_datetime):
    class FrozenDateTime(real_datetime):
        @classmethod
        def now(cls, tz=None):
            if tz is None:
                return _FROZEN_NOW.replace(tzinfo=None)
            return _FROZEN_NOW.astimezone(tz)

    return FrozenDateTime


class _FakeResponse:
    def __init__(self, body, headers=None):
        if isinstance(body, str):
            body = body.encode("utf-8")
        self._body = body
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc_val, exc_tb):
        return False

    def read(self):
        return self._body


def _patch_urlopen(monkeypatch, payloads):
    """Patch `urllib.request.urlopen` to dispatch per URL substring.

    `payloads` is a dict {url_substring: payload}. payload is a Python
    object (json-serialized), bytes/str (returned raw), or an Exception
    instance (raised on call). A list payload is served as page 1 of a
    paged endpoint, followed by an empty page."""

    def _fake_urlopen(req, timeout=None):
        target = req.full_url if hasattr(req, "full_url") else str(req)
        for needle, payload in payloads.items():
            if needle in target:
                if isinstance(payload, Exception):
                    raise payload
                if isinstance(payload, (bytes, str)):
                    return _FakeResponse(payload)
                # A list is one page; the walk ends on the empty page after it.
                if isinstance(payload, list) and "page=" in target and "page=1&" not in target:
                    return _FakeResponse(json.dumps([]))
                return _FakeResponse(json.dumps(payload))
        raise AssertionError(f"unexpected URL fetched: {target!r}")

    monkeypatch.setattr("urllib.request.urlopen", _fake_urlopen)


def _all_endpoints(*, shows=None, movies=None, show_ratings=None, movie_ratings=None):
    """Convenience: build a 4-endpoint payload dict default-empty per
    endpoint, so a single-branch test only specifies what it cares
    about."""
    return {
        "/users/me/watched/shows": shows if shows is not None else [],
        "/users/me/watched/movies": movies if movies is not None else [],
        "/users/me/ratings/shows": show_ratings if show_ratings is not None else [],
        "/users/me/ratings/movies": movie_ratings if movie_ratings is not None else [],
    }


def _run(module, monkeypatch, capsys, tmp_path, *, out_path=None, args=()):
    monkeypatch.setattr("sys.argv", ["trakt-watch-history.py", *args])
    monkeypatch.setattr(module, "datetime", _make_frozen_datetime(datetime))
    if out_path is None:
        out_path = tmp_path / "trakt-history.json"
    monkeypatch.setenv("TRAKT_HISTORY_OUT", str(out_path))
    # No Trakt credential in the container env — the gateway injects the
    # client id and OAuth token on the wire. Clear any inherited value so
    # the test proves the script needs none.
    monkeypatch.delenv("TRAKT_CLIENT_ID", raising=False)
    code = 0
    try:
        result = module.main()
        code = 0 if result is None else int(result)
    except SystemExit as exc:
        code = 0 if exc.code is None else int(exc.code)
    captured = capsys.readouterr()
    return code, captured.out, captured.err, out_path


# ---------------------------------------------------------------------------
# No credential gate — the container holds no Trakt credential; the
# gateway injects the client id and OAuth token on the wire. The
# happy-path and header tests below run with TRAKT_CLIENT_ID unset,
# proving the script needs none.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Happy path
# ---------------------------------------------------------------------------


def test_happy_path_full_payload_written_and_printed(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    """Both shows + movies + ratings populated → record sorted by
    `last_watched` desc, episodes summed across seasons, ratings
    attached by slug, stats consistent. The same record is written to
    TRAKT_HISTORY_OUT and printed to stdout."""
    shows_endpoint = [
        {
            "show": {
                "title": "Severance",
                "year": 2022,
                "ids": {"trakt": 100, "slug": "severance"},
            },
            "last_watched_at": "2026-04-25T12:00:00Z",
            "seasons": [
                {"episodes": [{"number": 1}, {"number": 2}, {"number": 3}]},
                {"episodes": [{"number": 1}, {"number": 2}]},
            ],
        },
        {
            "show": {
                "title": "Andor",
                "year": 2022,
                "ids": {"trakt": 101, "slug": "andor"},
            },
            "last_watched_at": "2026-04-29T20:00:00Z",
            "seasons": [{"episodes": [{"number": 1}]}],
        },
    ]
    movies_endpoint = [
        {
            "movie": {
                "title": "Dune Part Two",
                "year": 2024,
                "ids": {"trakt": 200, "slug": "dune-part-two"},
            },
            "last_watched_at": "2026-04-20T22:00:00Z",
        },
    ]
    show_ratings = [
        {"show": {"ids": {"slug": "severance"}}, "rating": 9},
    ]
    movie_ratings = [
        {"movie": {"ids": {"slug": "dune-part-two"}}, "rating": 10},
    ]
    _patch_urlopen(
        monkeypatch,
        {
            "/users/me/watched/shows": shows_endpoint,
            "/users/me/watched/movies": movies_endpoint,
            "/users/me/ratings/shows": show_ratings,
            "/users/me/ratings/movies": movie_ratings,
        },
    )

    code, out, _, out_path = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 0
    payload = json.loads(out)
    # The persisted record is byte-identical to what was printed.
    assert json.loads(out_path.read_text()) == payload
    # Versioned stateful-artifact record (state-schema.md, issue #33).
    assert payload["schema_version"] == trakt_watch_history.SCHEMA_VERSION
    # Sort: most recent first.
    assert [s["title"] for s in payload["shows"]] == ["Andor", "Severance"]
    severance = next(s for s in payload["shows"] if s["slug"] == "severance")
    assert severance["episodes_watched"] == 5
    assert severance["rating"] == 9
    assert payload["movies"][0]["rating"] == 10
    assert payload["stats"] == {"total_shows": 2, "total_movies": 1, "rated": 2}
    assert payload["fetched_at"] == _FROZEN_NOW.isoformat()


def test_show_without_rating_emits_none(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """Slug not in ratings → `rating: None` (not omitted), so the
    field is always present per the docstring."""
    _patch_urlopen(
        monkeypatch,
        _all_endpoints(
            shows=[
                {
                    "show": {
                        "title": "X",
                        "year": 2025,
                        "ids": {"trakt": 1, "slug": "x"},
                    },
                    "last_watched_at": "2026-04-01T00:00:00Z",
                    "seasons": [],
                },
            ]
        ),
    )

    _, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    payload = json.loads(out)
    assert payload["shows"][0]["rating"] is None
    assert payload["stats"]["rated"] == 0


def test_empty_history_is_a_valid_written_record(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    """No shows and no movies is a VALID state (fresh/privacy-restricted
    account) — the record is still written with empty arrays and
    zeroed stats, not treated as a failure."""
    _patch_urlopen(monkeypatch, _all_endpoints())

    code, out, _, out_path = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 0
    payload = json.loads(out_path.read_text())
    assert payload == json.loads(out)
    assert payload["shows"] == []
    assert payload["movies"] == []
    assert payload["stats"] == {"total_shows": 0, "total_movies": 0, "rated": 0}


def test_sync_summary_uses_prior_destination_without_changing_history(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    destination = tmp_path / "custom.json"
    for shows, expected in [([], False), ([], True), ([{"show": {"title": "Pilot"}}], False)]:
        _patch_urlopen(monkeypatch, _all_endpoints(shows=shows))
        code, out, _, _ = _run(
            trakt_watch_history,
            monkeypatch,
            capsys,
            tmp_path,
            out_path=destination,
            args=("--sync-summary",),
        )
        assert code == 0
        assert json.loads(out) == {"notify_empty": expected}
        record = json.loads(destination.read_text())
        assert "notify_empty" not in record
        assert record["stats"]["total_shows"] == len(shows)


def test_request_carries_gateway_headers(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """Each `api_get` constructs a Request with the gateway-routed Trakt
    headers: api-version, the placeholder api-key the gateway overwrites,
    browser UA, and the placeholder Bearer the gateway swaps. No real
    Trakt credential is sent from the container."""
    captured = {}

    def _capture(req, timeout=None):
        # Stash only the FIRST request — main() makes 4 api_get calls
        # back-to-back; the headers contract is identical across them,
        # so capturing once and asserting once is enough.
        if "request" not in captured:
            captured["request"] = req
        return _FakeResponse("[]")

    monkeypatch.setattr("urllib.request.urlopen", _capture)

    _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    headers = captured["request"].headers
    # `urllib.request.Request` normalizes header names by title-casing
    # the first letter of each word and lower-casing the rest, so the
    # documented `trakt-api-version` arrives back as `Trakt-api-version`.
    assert headers["Trakt-api-version"] == "2"
    # Placeholder api-key — the gateway overwrites it with the real
    # client id via a header-injection secret. No client id in the
    # container.
    assert headers["Trakt-api-key"] == "onecli-managed"
    # Placeholder Bearer — the gateway injects the real token. No
    # access/refresh token ever reaches this header.
    assert headers["Authorization"] == "Bearer onecli-managed"
    # Browser-shaped UA — Cloudflare in front of api.trakt.tv 403s
    # short custom UAs. Asserting on the Chrome marker keeps the test
    # robust against future Chrome version bumps in the UA literal
    # while still pinning the contract (real-browser shape).
    assert "Chrome/" in headers["User-agent"]
    assert headers["User-agent"].startswith("Mozilla/5.0")
    assert headers["Content-type"] == "application/json"


# ---------------------------------------------------------------------------
# Failure modes (each maps to fail() → exit 1 with JSON error)
# ---------------------------------------------------------------------------


def test_http_error_emits_status_and_bounded_preview(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    """`HTTPError` from urlopen → fail() with `Trakt API <path>
    returned HTTP <code>: <preview>`. The preview is bounded to
    `ERROR_PREVIEW_BYTES` even when the upstream body is much larger."""
    big_body = ("Z" * (trakt_watch_history.ERROR_PREVIEW_BYTES + 500)).encode("utf-8")
    error = urllib.error.HTTPError(
        url="https://api.trakt.tv/users/me/watched/shows",
        code=502,
        msg="Bad Gateway",
        hdrs=Message(),
        fp=io.BytesIO(big_body),
    )
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": error})

    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    payload = json.loads(out)
    assert "HTTP 502" in payload["error"]
    # Preview portion of the error message is bounded.
    assert payload["error"].count("Z") <= trakt_watch_history.ERROR_PREVIEW_BYTES + 50


def test_http_401_adds_gateway_reconnect_hint(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """A 401/403 means the gateway could not inject a Trakt token. The
    error must point the operator at reconnecting the gateway's Trakt
    connection — not a local re-auth (the container holds no tokens)."""
    error = urllib.error.HTTPError(
        url="https://api.trakt.tv/users/me/watched/shows",
        code=401,
        msg="Unauthorized",
        hdrs=Message(),
        fp=io.BytesIO(b""),
    )
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": error})

    code, out, err, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    payload = json.loads(out)
    assert "HTTP 401" in payload["error"]
    assert "gateway" in payload["error"].lower()
    # The same diagnostic reaches stderr for callers that read only stderr.
    assert err.startswith("trakt-watch-history: ")
    assert "HTTP 401" in err


def test_error_does_not_clobber_existing_record(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """A failed fetch must NOT overwrite a previously-written
    trakt-history.json — the error goes to stdout, the existing record
    on disk is left intact."""
    out_path = tmp_path / "trakt-history.json"
    out_path.write_text('{"schema_version": 1, "shows": ["previous"]}')

    error = urllib.error.HTTPError(
        url="https://api.trakt.tv/users/me/watched/shows",
        code=500,
        msg="Server Error",
        hdrs=Message(),
        fp=io.BytesIO(b""),
    )
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": error})

    code, out, _, returned_path = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    assert returned_path == out_path
    assert "error" in json.loads(out)
    # Prior record untouched.
    assert json.loads(out_path.read_text()) == {"schema_version": 1, "shows": ["previous"]}


def test_write_failure_surfaces_error_and_leaves_no_temp(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    """A fetch that succeeds but cannot persist (destination directory
    missing) surfaces the write failure via the `{"error": ...}` +
    exit-1 contract and leaves no stray `.tmp` file behind — the
    best-effort cleanup fires even though the temp was never created."""
    _patch_urlopen(monkeypatch, _all_endpoints())
    missing_dir = tmp_path / "nope"
    out_path = missing_dir / "trakt-history.json"

    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path, out_path=out_path)
    assert code == 1
    assert "could not write" in json.loads(out)["error"]
    # No temp artifact left dangling (directory never created).
    assert not missing_dir.exists()


def test_url_error_with_timeout_reason_message(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """`URLError(reason=TimeoutError())` → operator-friendly "timed
    out after Ns" message."""
    err = urllib.error.URLError(reason=TimeoutError("read timed out"))
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": err})

    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    payload = json.loads(out)
    assert "timed out after" in payload["error"]
    assert str(trakt_watch_history.TIMEOUT_SECONDS) in payload["error"]


def test_url_error_other_reason_emits_network_error(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    """`URLError` with non-timeout reason → "network error: <reason>"
    so the operator sees the underlying cause."""
    err = urllib.error.URLError(reason="Name or service not known")
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": err})

    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    payload = json.loads(out)
    assert "network error: Name or service not known" in payload["error"]


def test_bare_timeout_error_defensive_fallback(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """Defensive `except TimeoutError` keeps a stable error message
    if the stdlib ever stops wrapping in URLError. The marker `(bare
    TimeoutError)` makes that drift immediately visible in the run
    log."""
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": TimeoutError("raw")})

    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    payload = json.loads(out)
    assert "(bare TimeoutError)" in payload["error"]


def test_non_json_response_emits_preview(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """Non-JSON body → JSONDecodeError → fail() with `non-JSON
    response: <error>; preview=...`. Preview is sourced from the raw
    bytes for byte-bound consistency."""
    _patch_urlopen(monkeypatch, {"/users/me/watched/shows": b"<html>not json</html>"})

    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    payload = json.loads(out)
    assert "non-JSON response" in payload["error"]
    assert "preview=" in payload["error"]


# ---------------------------------------------------------------------------
# Pagination and per-season data (#89)
# ---------------------------------------------------------------------------


def _show(n: int, seasons=None) -> dict:
    entry = {
        "show": {"title": f"Show {n}", "year": 2020, "ids": {"trakt": n, "slug": f"show-{n}"}},
        "last_watched_at": f"2026-01-{(n % 28) + 1:02d}T00:00:00.000Z",
    }
    if seasons is not None:
        entry["seasons"] = seasons
    return entry


def _paged_urlopen(monkeypatch, pages_by_endpoint, *, with_count=True):
    """Serve each endpoint's pages by the `page=` query; record every URL."""
    fetched: list[str] = []

    def _fake(req, timeout=None):
        url = req.full_url
        fetched.append(url)
        for endpoint, pages in pages_by_endpoint.items():
            if endpoint in url:
                page = int(url.split("page=")[1].split("&")[0]) if "page=" in url else 1
                headers = {"X-Pagination-Page-Count": str(len(pages))} if with_count else {}
                return _FakeResponse(json.dumps(pages[page - 1]), headers)
        raise AssertionError(f"unexpected URL fetched: {url!r}")

    monkeypatch.setattr("urllib.request.urlopen", _fake)
    return fetched


def test_every_page_of_watched_shows_is_saved(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """#89: a 345-show history used to stop at the first 100."""
    shows = [_show(n, seasons=[{"episodes": [{"number": 1}]}]) for n in range(1, 251)]
    pages = [shows[0:100], shows[100:200], shows[200:250]]
    fetched = _paged_urlopen(
        monkeypatch,
        {
            "/users/me/watched/shows": pages,
            "/users/me/watched/movies": [[]],
            "/users/me/ratings/shows": [[]],
            "/users/me/ratings/movies": [[]],
        },
    )
    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 0
    record = json.loads(out)
    assert record["stats"]["total_shows"] == 250
    assert sum("watched/shows" in url for url in fetched) == 3


def test_without_a_page_count_only_an_empty_page_ends_the_walk(
    trakt_watch_history, monkeypatch, capsys, tmp_path
):
    """#91 review: Trakt's effective page size can be below the requested
    limit, so a short page is not the last one."""
    shows = [_show(n, seasons=[]) for n in range(1, 91)]
    fetched = _paged_urlopen(
        monkeypatch,
        {
            "/users/me/watched/shows": [shows[0:50], shows[50:90], []],
            "/users/me/watched/movies": [[]],
            "/users/me/ratings/shows": [[]],
            "/users/me/ratings/movies": [[]],
        },
        with_count=False,
    )
    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 0
    assert json.loads(out)["stats"]["total_shows"] == 90
    assert sum("watched/shows" in url for url in fetched) == 3


def test_watched_shows_ask_for_season_progress(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """#91 review: Trakt omits season progress unless extended=progress is sent."""
    fetched = _paged_urlopen(
        monkeypatch,
        {
            "/users/me/watched/shows": [[]],
            "/users/me/watched/movies": [[]],
            "/users/me/ratings/shows": [[]],
            "/users/me/ratings/movies": [[]],
        },
    )
    code, _, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 0
    shows_urls = [url for url in fetched if "watched/shows" in url]
    assert shows_urls and all("extended=progress" in url for url in shows_urls)


def test_missing_seasons_are_unknown_not_zero(trakt_watch_history, monkeypatch, capsys, tmp_path):
    """#89: a show without per-season data has an unknown count, reported loudly."""
    _patch_urlopen(
        monkeypatch,
        _all_endpoints(shows=[_show(1), _show(2, seasons=[{"episodes": [{}, {}]}])]),
    )
    code, out, err, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 0
    counts = {s["slug"]: s["episodes_watched"] for s in json.loads(out)["shows"]}
    assert counts == {"show-1": None, "show-2": 2}
    assert "1 of 2 shows came back without per-season progress" in err


def test_an_endless_page_count_is_refused(trakt_watch_history, monkeypatch, capsys, tmp_path):
    full = [_show(n, seasons=[]) for n in range(trakt_watch_history.PAGE_LIMIT)]

    def _fake(req, timeout=None):
        return _FakeResponse(json.dumps(full), {"X-Pagination-Page-Count": "100000"})

    monkeypatch.setattr("urllib.request.urlopen", _fake)
    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    error = json.loads(out)["error"]
    assert "refusing an unbounded crawl" in error
    assert "raise MAX_PAGES" in error


def test_a_non_list_page_names_the_remedy(trakt_watch_history, monkeypatch, capsys, tmp_path):
    def _fake(req, timeout=None):
        return _FakeResponse(json.dumps({"unexpected": True}))

    monkeypatch.setattr("urllib.request.urlopen", _fake)
    code, out, _, _ = _run(trakt_watch_history, monkeypatch, capsys, tmp_path)
    assert code == 1
    assert "retry the fetch" in json.loads(out)["error"]
