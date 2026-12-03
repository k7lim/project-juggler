"""Hermes SQLite state.db sessions participate in both fs_store and fs_index."""
import json
import sqlite3

import pytest

from pj import cli, fs_index, fs_store, schedule, search, session_store
from pj.parsers import hermes
from tests.test_fs_index import home  # noqa: F401


def _init_hermes_db(db_path):
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript("""
        CREATE TABLE sessions (
            id TEXT PRIMARY KEY,
            source TEXT NOT NULL,
            model TEXT,
            title TEXT,
            cwd TEXT,
            chat_id TEXT,
            chat_type TEXT,
            thread_id TEXT,
            started_at REAL NOT NULL,
            ended_at REAL,
            last_activity_at REAL,
            message_count INTEGER DEFAULT 0,
            tool_call_count INTEGER DEFAULT 0,
            api_call_count INTEGER DEFAULT 0,
            input_tokens INTEGER DEFAULT 0,
            output_tokens INTEGER DEFAULT 0,
            cache_read_tokens INTEGER DEFAULT 0,
            transcript_revision INTEGER DEFAULT 0
        );
        CREATE TABLE messages (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id TEXT NOT NULL,
            role TEXT NOT NULL,
            content TEXT,
            tool_name TEXT,
            tool_calls TEXT,
            timestamp REAL NOT NULL,
            message_uid TEXT
        );
    """)
    return conn


def _populate_sample_db(hermes_dir):
    db_path = hermes_dir / "state.db"
    conn = _init_hermes_db(db_path)
    with conn:
        # 1. Telegram DM (no cwd, ongoing last_activity_at)
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("tg-sess-1", "telegram", "glm-5.3-flash", "Trip planning", None,
             "8656123842", "dm", None, 1790000000.0, None, 1792750990.0,
             3, 1, 2, 1200, 300, 400, 2),
        )
        conn.executemany(
            "INSERT INTO messages(session_id, role, content, tool_name, tool_calls, timestamp, message_uid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("tg-sess-1", "user", "Let us check Shillong routing needle", None, None, 1790000001.0, "u1"),
                ("tg-sess-1", "assistant", "Looking up flights", None,
                 json.dumps([{"function": {"name": "web_search"}}]), 1790000002.0, "a1"),
                ("tg-sess-1", "tool", "DEL -> GAU nonstop", "web_search", None, 1790000003.0, "t1"),
                ("tg-sess-1", "session_meta", "ignored-meta-needle", None, None, 1790000004.0, "m1"),
            ],
        )
        # 2. CLI session (with cwd)
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("cli-sess-1", "cli", "gpt-5.5", None, "/w/myrepo",
             None, None, None, 1791000000.0, 1791000060.0, 1791000060.0,
             2, 0, 1, 500, 100, 0, 1),
        )
        conn.executemany(
            "INSERT INTO messages(session_id, role, content, tool_name, tool_calls, timestamp, message_uid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("cli-sess-1", "user", "Fix auth middleware bug\nsecond line", None, None, 1791000001.0, "u2"),
                ("cli-sess-1", "assistant", "Patched auth token check", None, None, 1791000010.0, "a2"),
            ],
        )
        # 3. Cron session (excluded by default)
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("cron-sess-1", "cron", "glm-5.3-flash", "Nightly job", None,
             None, None, None, 1792000000.0, 1792000010.0, 1792000010.0,
             1, 0, 1, 100, 20, 0, 1),
        )
        conn.execute(
            "INSERT INTO messages(session_id, role, content, tool_name, tool_calls, timestamp, message_uid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("cron-sess-1", "user", "cron-only-needle", None, None, 1792000001.0, "c1"),
        )
    conn.close()
    return db_path


def test_parse_hermes_sessions_and_cron_filter(tmp_path, monkeypatch):
    hermes._STAT_CACHE.clear()
    db_path = _populate_sample_db(tmp_path / ".hermes")
    listed = hermes.list_sessions(str(tmp_path / ".hermes"))
    assert listed == [f"{db_path}#tg-sess-1", f"{db_path}#cli-sess-1"]

    tg = hermes.parse_session(f"{db_path}#tg-sess-1")
    assert tg is not None
    assert tg.session_id == "tg-sess-1"
    assert tg.agent == "hermes"
    assert tg.channel == "telegram"
    assert tg.workspace is None
    assert tg.model == "glm-5.3-flash"
    assert tg.title == "Trip planning"
    assert tg.ended_at == 1792750990 * 1000
    assert [m.role for m in tg.messages] == ["user", "assistant", "tool"]
    assert "[Tool: web_search]" in tg.messages[1].content
    assert tg.tokens == {"input_tokens": 1200, "cached_input_tokens": 400,
                         "output_tokens": 300, "total_tokens": 1500}

    cli_s = hermes.parse_session(f"{db_path}#cli-sess-1")
    assert cli_s is not None
    assert cli_s.workspace == "/w/myrepo"
    assert cli_s.title == "Fix auth middleware bug"
    assert cli_s.channel == "cli"

    # Opt-in cron inclusion
    monkeypatch.setenv("PJ_HERMES_INCLUDE_CRON", "1")
    listed_all = hermes.list_sessions(str(tmp_path / ".hermes"))
    assert f"{db_path}#cron-sess-1" in listed_all


@pytest.mark.parametrize("backend", [fs_store, fs_index])
def test_hermes_store_and_index_parity(home, monkeypatch, capsys, backend):
    hermes._STAT_CACHE.clear()
    _populate_sample_db(home / ".hermes")
    monkeypatch.setattr(session_store, "_store", backend)
    if backend is fs_index:
        backend.refresh()

    projects = backend.list_projects()
    paths = {p["path"] for p in projects}
    assert paths == {"hermes:telegram", "/w/myrepo"}

    # pj next excludes synthetic hermes:telegram bucket
    scored = schedule.score_projects(
        [{"path": p["path"], "state": "active", "last_active": p["last_active"]}
         for p in projects],
        recent_counts={},
    )
    assert [p["path"] for p in scored] == ["/w/myrepo"]

    # Content search finds Telegram DM and excludes cron + session_meta
    hits = backend.search_content("Shillong routing needle")
    assert len(hits) == 1
    assert hits[0]["session_id"] == "tg-sess-1"
    assert hits[0]["path"] == "hermes:telegram"
    assert hits[0]["channel"] == "telegram"
    assert hits[0]["model"] == "glm-5.3-flash"
    assert not backend.search_content("cron-only-needle")
    assert not backend.search_content("ignored-meta-needle")

    # get_session opens virtual #session_id path
    full = backend.get_session("tg-sess-1")
    assert full is not None
    assert full["channel"] == "telegram"
    assert len(full["messages"]) == 3

    # End-to-end pj search surfaces model + channel
    results = search.search("Shillong routing")
    assert len(results) == 1
    sess = results[0]["matching_sessions"][0]
    assert sess["session_id"] == "tg-sess-1"
    assert sess["model"] == "glm-5.3-flash"
    assert sess["channel"] == "telegram"

    cli.main(["search", "Shillong"])
    assert "tg-sess-1" in capsys.readouterr().out


def test_hermes_mirror_node_provenance_and_incremental_append(home, monkeypatch):
    hermes._STAT_CACHE.clear()
    mirror_dir = home / ".local/share/pj/mirrors/janine/hermes"
    db_path = _populate_sample_db(mirror_dir)
    monkeypatch.setenv("PJ_SOURCES", f"hermes:{mirror_dir}")
    monkeypatch.setattr(session_store, "_store", fs_index)

    fs_index.refresh()
    hits = fs_index.search_content("Shillong routing needle")
    assert len(hits) == 1
    assert hits[0]["node"] == "janine"
    assert hits[0]["channel"] == "telegram"

    # Append a new turn to tg-sess-1 in state.db; fs_index detects it without full rebuild
    conn = sqlite3.connect(db_path)
    with conn:
        conn.execute(
            "INSERT INTO messages(session_id, role, content, tool_name, tool_calls, timestamp, message_uid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            ("tg-sess-1", "user", "New appended guwahati-decision turn", None, None, 1792751050.0, "u99"),
        )
        conn.execute(
            "UPDATE sessions SET message_count = message_count + 1, transcript_revision = transcript_revision + 1,"
            " last_activity_at = 1792751050.0 WHERE id = 'tg-sess-1'"
        )
    conn.close()

    # Even before refresh, dirty check finds the appended turn
    hits2 = fs_index.search_content("guwahati-decision")
    assert len(hits2) == 1
    assert hits2[0]["session_id"] == "tg-sess-1"
    assert hits2[0]["node"] == "janine"
