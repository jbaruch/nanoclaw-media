"""Tests for skills/youtube-comment-check/scripts/stamp-cursor.py."""

from __future__ import annotations

import importlib.util
import json
import os
import stat
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT_REL = "skills/youtube-comment-check/scripts/stamp-cursor.py"


@pytest.fixture
def stamp_module():
    spec = importlib.util.spec_from_file_location(
        "stamp_cursor_youtube_comment_check_under_test", REPO_ROOT / SCRIPT_REL
    )
    if spec is None or spec.loader is None:
        raise ImportError("cannot load module spec")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_stamp_writes_supported_schema_and_utc_iso(stamp_module, tmp_path):
    cursor = tmp_path / "cursor.json"
    now = datetime(2026, 5, 2, 3, 14, 7, tzinfo=UTC)
    payload = stamp_module.stamp(cursor, now)
    assert payload["status"] == "stamped"
    assert payload["last_run"] == "2026-05-02T03:14:07Z"
    assert payload["cursor_path"] == str(cursor)
    on_disk = json.loads(cursor.read_text())
    assert on_disk["schema_version"] == 1  # Legacy invocation keeps its v1 shape.
    assert on_disk["last_run"] == "2026-05-02T03:14:07Z"


def test_stamp_creates_parent_dirs(stamp_module, tmp_path):
    cursor = tmp_path / "nested" / "deeper" / "cursor.json"
    now = datetime(2026, 5, 2, 3, 0, tzinfo=UTC)
    stamp_module.stamp(cursor, now)
    assert cursor.exists()


def test_stamp_overwrites_existing_cursor(stamp_module, tmp_path):
    cursor = tmp_path / "cursor.json"
    cursor.write_text(json.dumps({"schema_version": 1, "last_run": "2026-04-23T01:00:00Z"}))
    now = datetime(2026, 5, 2, 3, 0, tzinfo=UTC)
    stamp_module.stamp(cursor, now)
    on_disk = json.loads(cursor.read_text())
    assert on_disk["last_run"] == "2026-05-02T03:00:00Z"


def test_stamp_leaves_no_tempfile_debris(stamp_module, tmp_path):
    cursor = tmp_path / "cursor.json"
    now = datetime(2026, 5, 2, 3, 0, tzinfo=UTC)
    stamp_module.stamp(cursor, now)
    leftover = list(tmp_path.glob(".cursor.json.*.tmp"))
    assert leftover == []


def test_stamp_preserves_existing_file_mode(stamp_module, tmp_path):
    cursor = tmp_path / "cursor.json"
    cursor.write_text(json.dumps({"schema_version": 1, "last_run": "2026-04-23T00:00:00Z"}))
    os.chmod(cursor, 0o600)
    now = datetime(2026, 5, 2, 3, 0, tzinfo=UTC)
    stamp_module.stamp(cursor, now)
    after_mode = stat.S_IMODE(os.stat(cursor).st_mode)
    assert after_mode == 0o600


def test_main_emits_status_stamped_and_exits_zero(tmp_path):
    cursor = tmp_path / "cursor.json"
    env = {**os.environ, "YOUTUBE_COMMENT_CHECK_CURSOR": str(cursor)}
    proc = subprocess.run(
        ["python3", str(REPO_ROOT / SCRIPT_REL)],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    assert proc.returncode == 0
    payload = json.loads(proc.stdout)
    assert payload["status"] == "stamped"
    assert payload["last_run"].endswith("Z")
    assert cursor.exists()


def test_main_cli_flag_overrides_env_var(tmp_path):
    env_cursor = tmp_path / "from-env.json"
    flag_cursor = tmp_path / "from-flag.json"
    env = {**os.environ, "YOUTUBE_COMMENT_CHECK_CURSOR": str(env_cursor)}
    proc = subprocess.run(
        ["python3", str(REPO_ROOT / SCRIPT_REL), "--cursor", str(flag_cursor)],
        capture_output=True,
        text=True,
        timeout=10,
        env=env,
    )
    assert proc.returncode == 0
    assert flag_cursor.exists()
    assert not env_cursor.exists()


def test_main_accepts_explicit_fetch_watermark(tmp_path):
    cursor = tmp_path / "cursor.json"
    fetch_start = "2026-05-02T03:00:00Z"
    code = (
        "import runpy, sys; "
        "from datetime import datetime; "
        "script = sys.argv.pop(1); "
        "main = runpy.run_path(script)['main']; "
        "clock = type('Clock', (datetime,), {"
        "'now': staticmethod(lambda _: datetime.fromisoformat('2026-05-02T03:14:07Z'))}); "
        "main.__globals__['datetime'] = clock; "
        "sys.exit(main())"
    )
    proc = subprocess.run(
        [
            sys.executable,
            "-c",
            code,
            str(REPO_ROOT / SCRIPT_REL),
            "--cursor",
            str(cursor),
            "--fetch-started-at",
            fetch_start,
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 0, proc.stderr
    persisted = {
        "schema_version": 2,
        "last_run": "2026-05-02T03:14:07Z",
        "fetch_started_at": fetch_start,
    }
    assert json.loads(cursor.read_text()) == persisted
    assert json.loads(proc.stdout) == {
        "status": "stamped",
        "last_run": persisted["last_run"],
        "fetch_started_at": fetch_start,
        "cursor_path": str(cursor),
    }


def test_invalid_watermark_never_overwrites_cursor(tmp_path):
    cursor = tmp_path / "cursor.json"
    before = '{"schema_version": 1, "last_run": "2026-05-01T12:00:00Z"}'
    cursor.write_text(before)
    invalid = "not a timestamp"
    proc = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / SCRIPT_REL),
            "--cursor",
            str(cursor),
            "--fetch-started-at",
            invalid,
        ],
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert proc.returncode == 2
    assert proc.stdout == ""
    assert "pass the confirmed fetch_started_at as YYYY-MM-DDTHH:MM:SSZ" in proc.stderr
    assert invalid not in proc.stderr
    assert cursor.read_text() == before


def test_main_exits_2_on_write_failure(tmp_path):
    locked_dir = tmp_path / "locked"
    locked_dir.mkdir()
    cursor = locked_dir / "cursor.json"
    os.chmod(locked_dir, 0o500)
    try:
        proc = subprocess.run(
            ["python3", str(REPO_ROOT / SCRIPT_REL), "--cursor", str(cursor)],
            capture_output=True,
            text=True,
            timeout=10,
        )
        assert proc.returncode == 2
        assert "stamp-cursor:" in proc.stderr
    finally:
        os.chmod(locked_dir, 0o700)
