"""Slice 2 (pj-9zm): token-budgeted retrieval (msg_idx, --around, --compact, --max-chars)."""
from __future__ import annotations

import json
import sqlite3

import pytest

from pj import cli, fs_index, fs_store, search, session_store
from pj.parsers import hermes
from tests.test_fs_index import claude_session, home, sessions_home  # noqa: F401
from tests.test_hermes import _init_hermes_db


def _make_hermes_long_session(home_dir, *, sid: str = "tg-long-1", count: int = 20):
    """Create a Hermes Telegram DM with interleaved user, assistant, tool, and system messages."""
    hermes._STAT_CACHE.clear()
    db_path = home_dir / ".hermes" / "state.db"
    conn = _init_hermes_db(db_path)
    msgs = []
    ts = 1790000000.0
    for i in range(count):
        if i % 4 == 0:
            role = "user"
            content = f"User turn {i}: discussing topic-{i}"
            tool_name = None
            tool_calls = None
        elif i % 4 == 1:
            role = "assistant"
            content = f"Assistant plan {i}: working on topic-{i - 1}"
            tool_name = None
            tool_calls = json.dumps([{"function": {"name": "web_search"}}])
        elif i % 4 == 2:
            role = "tool"
            content = f"Tool output {i}: raw payload for topic-{i - 2}"
            tool_name = "web_search"
            tool_calls = None
        else:
            role = "assistant"
            content = f"Assistant answer {i}: concluded topic-{i - 3}"
            tool_name = None
            tool_calls = None
        msgs.append((sid, role, content, tool_name, tool_calls, ts + i, f"m{i}"))

    with conn:
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (sid, "telegram", "glm-5.3-flash", "Long DM thread", None,
             "8656123842", "dm", None, ts, None, ts + count,
             count, count // 4, count // 2, 1000, 500, 200, 1),
        )
        conn.executemany(
            "INSERT INTO messages(session_id, role, content, tool_name, tool_calls, timestamp, message_uid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            msgs,
        )
    conn.close()
    return db_path


@pytest.mark.parametrize("backend", [fs_store, fs_index])
def test_search_content_hits_include_msg_idx_across_backends(home, monkeypatch, backend):
    claude_session(home, "alpha", "c-idx", 10, [
        ("user", "Opening question"),
        ("assistant", "First reply"),
        ("user", "Middle question with target-beacon here"),
        ("assistant", "Closing reply"),
    ])
    _make_hermes_long_session(home, sid="tg-long-1", count=16)
    monkeypatch.setattr(session_store, "_store", backend)
    if backend is fs_index:
        backend.refresh()

    # Backend search_content directly
    hits = backend.search_content("target-beacon")
    assert len(hits) == 1
    assert hits[0]["msg_idx"] == 2

    # End-to-end pj search (backend path)
    results = search.search("target-beacon")
    assert len(results) == 1
    assert results[0]["matching_sessions"][0]["msg_idx"] == 2

    # End-to-end pj search (scan path via --project and --regex)
    scan_results = search.search("target-beacon", project="alpha")
    assert len(scan_results) == 1
    assert scan_results[0]["matching_sessions"][0]["msg_idx"] == 2

    regex_results = search.search("target-beac(on|off)", regex=True)
    assert len(regex_results) == 1
    assert regex_results[0]["matching_sessions"][0]["msg_idx"] == 2

    # Hermes hit at msg_idx=12 ("User turn 12: discussing topic-12")
    h_results = search.search("topic-12")
    assert len(h_results) == 1
    assert h_results[0]["matching_sessions"][0]["msg_idx"] == 12


def test_chat_around_window_unfiltered_and_filtered(home, monkeypatch, capsys):
    _make_hermes_long_session(home, sid="tg-long-1", count=20)
    monkeypatch.setattr(session_store, "_store", fs_store)

    # Unfiltered: --around 10 --window 2 -> idx 8, 9, 10, 11, 12
    cli.main(["chat", "tg-long-1", "--around", "10", "--window", "2"])
    env = json.loads(capsys.readouterr().out)
    assert env["success"] is True
    assert env["meta"]["around"] == 10
    assert env["meta"]["window"] == 2
    assert env["meta"]["total_messages"] == 20
    assert [m["idx"] for m in env["data"]["messages"]] == [8, 9, 10, 11, 12]

    # Filtered (--no-tools --roles user,assistant): tool messages (2, 6, 10, 14, 18) are dropped,
    # original idx values are preserved, and --around 10 centers on closest kept message (9 or 11).
    cli.main(["chat", "tg-long-1", "--around", "10", "--window", "1", "--no-tools", "--roles", "user,assistant"])
    env2 = json.loads(capsys.readouterr().out)
    assert env2["success"] is True
    roles = {m["role"] for m in env2["data"]["messages"]}
    assert roles <= {"user", "assistant"}
    idxs = [m["idx"] for m in env2["data"]["messages"]]
    assert len(idxs) == 3
    assert 9 in idxs and 11 in idxs
    # Tool call annotation lines stripped when --no-tools
    assert all("[Tool: web_search]" not in m["content"] for m in env2["data"]["messages"])


def test_chat_around_preserves_idx_for_claude_code_with_no_tools(home, monkeypatch, capsys):
    # Claude Code session with tool_use/tool_result between user/assistant turns
    path = sessions_home(home) / ".claude/projects/-w-alpha/c-tools.jsonl"
    path.parent.mkdir(parents=True, exist_ok=True)
    rows = [
        {"uuid": "u0", "parentUuid": None, "type": "user", "sessionId": "c-tools", "cwd": "/w/alpha",
         "timestamp": "2026-10-21T00:00:00Z", "message": {"role": "user", "content": "msg zero"}},
        {"uuid": "a1", "parentUuid": "u0", "type": "assistant", "sessionId": "c-tools", "cwd": "/w/alpha",
         "timestamp": "2026-10-21T00:00:01Z", "message": {"role": "assistant", "content": [
             {"type": "tool_use", "id": "t1", "name": "Read", "input": {}},
         ]}},
        {"uuid": "u2", "parentUuid": "a1", "type": "user", "sessionId": "c-tools", "cwd": "/w/alpha",
         "timestamp": "2026-10-21T00:00:02Z", "message": {"role": "user", "content": [
             {"type": "tool_result", "tool_use_id": "t1", "content": "file contents"},
         ]}},
        {"uuid": "a3", "parentUuid": "u2", "type": "assistant", "sessionId": "c-tools", "cwd": "/w/alpha",
         "timestamp": "2026-10-21T00:00:03Z", "message": {"role": "assistant", "content": "target-claude-hit"}},
        {"uuid": "u4", "parentUuid": "a3", "type": "user", "sessionId": "c-tools", "cwd": "/w/alpha",
         "timestamp": "2026-10-21T00:00:04Z", "message": {"role": "user", "content": "followup"}},
    ]
    path.write_text("".join(json.dumps(r) + "\n" for r in rows))
    monkeypatch.setattr(session_store, "_store", fs_store)

    # Search finds msg_idx=3
    res = search.search("target-claude-hit")
    assert res[0]["matching_sessions"][0]["msg_idx"] == 3

    # pj chat --around 3 --window 0 --no-tools lands on "target-claude-hit" (idx=3)
    cli.main(["chat", "c-tools", "--around", "3", "--window", "0", "--no-tools"])
    env = json.loads(capsys.readouterr().out)
    assert [m["idx"] for m in env["data"]["messages"]] == [3]
    assert env["data"]["messages"][0]["content"] == "target-claude-hit"


def test_chat_around_validation_errors(home, monkeypatch, capsys):
    _make_hermes_long_session(home, sid="tg-long-1", count=8)
    monkeypatch.setattr(session_store, "_store", fs_store)

    with pytest.raises(SystemExit) as exc:
        cli.main(["chat", "tg-long-1", "--around", "2", "--last", "3"])
    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False

    with pytest.raises(SystemExit) as exc2:
        cli.main(["chat", "tg-long-1", "--around", "-1"])
    assert exc2.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False

    with pytest.raises(SystemExit) as exc3:
        cli.main(["chat", "tg-long-1", "--around", "2", "--window", "-1"])
    assert exc3.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False


def test_search_compact_and_max_chars(home, monkeypatch, capsys):
    hermes._STAT_CACHE.clear()
    mirror_dir = home / ".local/share/pj/mirrors/janine/hermes"
    db_path = mirror_dir / "state.db"
    conn = _init_hermes_db(db_path)
    with conn:
        conn.execute(
            "INSERT INTO sessions VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            ("tg-compact-1", "telegram", "glm-5.3-flash", "Compact search test", None,
             "8656123842", "dm", None, 1790000000.0, None, 1792750990.0,
             3, 0, 1, 100, 50, 0, 1),
        )
        conn.executemany(
            "INSERT INTO messages(session_id, role, content, tool_name, tool_calls, timestamp, message_uid)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)",
            [
                ("tg-compact-1", "user", "hello", None, None, 1790000001.0, "m0"),
                ("tg-compact-1", "assistant", "hi", None, None, 1790000002.0, "m1"),
                ("tg-compact-1", "user", "We decided on budget-beacon " + ("detail " * 40), None, None, 1790000003.0, "m2"),
            ],
        )
    conn.close()
    monkeypatch.setenv("PJ_SOURCES", f"hermes:{mirror_dir}")
    monkeypatch.setattr(session_store, "_store", fs_store)

    cli.main(["search", "budget-beacon", "--compact"])
    out = capsys.readouterr().out
    # Zero JSON envelope, zero ANSI codes
    assert not out.lstrip().startswith("{")
    assert "\033[" not in out
    assert "tg-compact-1" in out
    assert "hermes@janine:telegram" in out
    assert "#2" in out
    assert "budget-beacon" in out

    # Hard cap with --max-chars
    cli.main(["search", "budget-beacon", "--compact", "--max-chars", "120"])
    capped = capsys.readouterr().out
    assert len(capped.rstrip("\n")) <= 120
    assert "truncated" in capped


def test_chat_compact_defaults_and_max_chars(home, monkeypatch, capsys):
    _make_hermes_long_session(home, sid="tg-long-1", count=20)
    monkeypatch.setattr(session_store, "_store", fs_store)

    # --compact defaults to --no-tools --roles user,assistant
    cli.main(["chat", "tg-long-1", "--around", "12", "--window", "2", "--compact"])
    out = capsys.readouterr().out
    assert not out.lstrip().startswith("{")
    assert "\033[" not in out
    assert "session=tg-long-1" in out
    assert "agent=hermes" in out
    assert "channel=telegram" in out
    assert "[#12 user]" in out
    assert "Tool output" not in out
    assert "[Tool: web_search]" not in out

    # Explicit --roles overrides --compact's default roles
    cli.main(["chat", "tg-long-1", "--around", "12", "--window", "2", "--compact", "--roles", "user"])
    user_only = capsys.readouterr().out
    assert "[#12 user]" in user_only
    assert " assistant]" not in user_only

    # Hard cap with --max-chars
    cli.main(["chat", "tg-long-1", "--compact", "--max-chars", "220"])
    capped = capsys.readouterr().out
    assert len(capped.rstrip("\n")) <= 220
    assert "truncated" in capped


def test_compact_and_max_chars_validation(home, monkeypatch, capsys):
    _make_hermes_long_session(home, sid="tg-long-1", count=4)
    monkeypatch.setattr(session_store, "_store", fs_store)

    with pytest.raises(SystemExit) as exc:
        cli.main(["search", "topic", "--compact", "--pretty"])
    assert exc.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False

    with pytest.raises(SystemExit) as exc2:
        cli.main(["chat", "tg-long-1", "--compact", "--pretty"])
    assert exc2.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False

    with pytest.raises(SystemExit) as exc3:
        cli.main(["chat", "tg-long-1", "--compact", "--max-chars", "0"])
    assert exc3.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False

    with pytest.raises(SystemExit) as exc4:
        cli.main(["search", "topic", "--compact", "--max-chars", "-5"])
    assert exc4.value.code == 1
    assert json.loads(capsys.readouterr().out)["success"] is False


def test_max_chars_preserves_valid_json_in_default_mode(home, monkeypatch, capsys):
    _make_hermes_long_session(home, sid="tg-long-1", count=20)
    monkeypatch.setattr(session_store, "_store", fs_store)

    cli.main(["chat", "tg-long-1", "--max-chars", "900"])
    raw = capsys.readouterr().out.rstrip("\n")
    assert len(raw) <= 900
    parsed = json.loads(raw)
    assert parsed["success"] is True
    assert parsed["meta"]["truncated"] is True
    assert len(parsed["data"]["messages"]) < 20



