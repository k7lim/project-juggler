"""Hermes Agent SQLite session store parser.

Hermes persists sessions and messages in ``~/.hermes/state.db`` (SQLite WAL).
Because all sessions live in one database file rather than one file per
session, ``list_sessions`` emits virtual paths ``<db_path>#<session_id>``.
``stat_session`` provides per-session change signatures (with a DB-mtime fast
path) so ``fs_index`` re-parses only sessions whose transcript changed.

Automated ``cron`` sessions are excluded by default (set
``PJ_HERMES_INCLUDE_CRON=1`` to include them).
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from urllib.request import pathname2url

from .base import NormalizedMessage, NormalizedSession

agent_slug = "hermes"

_DB_NAME = "state.db"
_SKIP_ROLES = frozenset({"session_meta"})

# Per-DB stat cache: db_path -> (db_file_sig, {session_id: (size_sig, mtime_ns)})
_STAT_CACHE: dict[str, tuple[tuple[int, int], dict[str, tuple[int, int]]]] = {}


def detect_roots() -> list[str]:
    home = os.environ.get("HERMES_HOME")
    root = Path(home).expanduser() if home else Path.home() / ".hermes"
    if (root / _DB_NAME).is_file():
        return [str(root.resolve())]
    return []


def _include_cron() -> bool:
    return os.environ.get("PJ_HERMES_INCLUDE_CRON") == "1"


def _db_file_sig(db_path: str) -> tuple[int, int] | None:
    """Aggregate (size, newest mtime_ns) across state.db and its WAL if present."""
    try:
        st = os.stat(db_path)
    except OSError:
        return None
    size, mtime = st.st_size, st.st_mtime_ns
    try:
        wal = os.stat(f"{db_path}-wal")
        size += wal.st_size
        mtime = max(mtime, wal.st_mtime_ns)
    except OSError:
        pass
    return size, mtime


def _connect_ro(db_path: str) -> sqlite3.Connection | None:
    uri = f"file:{pathname2url(db_path)}?mode=ro"
    try:
        conn = sqlite3.connect(uri, uri=True, timeout=2.0)
        conn.row_factory = sqlite3.Row
        return conn
    except sqlite3.Error:
        try:
            conn = sqlite3.connect(f"{uri}&immutable=1", uri=True, timeout=2.0)
            conn.row_factory = sqlite3.Row
            return conn
        except sqlite3.Error:
            return None


def _split_path(path: str) -> tuple[str, str] | None:
    if "#" not in path:
        return None
    db_path, sid = path.rsplit("#", 1)
    return (db_path, sid) if db_path and sid else None


def _table_columns(conn: sqlite3.Connection, table: str) -> set[str]:
    try:
        return {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    except sqlite3.Error:
        return set()


def _ms(seconds) -> int | None:
    if seconds is None:
        return None
    try:
        val = float(seconds)
    except (TypeError, ValueError):
        return None
    if val <= 0:
        return None
    # Hermes stores epoch seconds (float); guard if already ms.
    return int(val) if val > 1e12 else int(val * 1000)


def _ns(seconds) -> int:
    ms = _ms(seconds)
    return ms * 1_000_000 if ms is not None else 0


def _load_stat_map(db_path: str) -> dict[str, tuple[int, int]] | None:
    sig = _db_file_sig(db_path)
    if sig is None:
        _STAT_CACHE.pop(db_path, None)
        return None
    cached = _STAT_CACHE.get(db_path)
    if cached is not None and cached[0] == sig:
        return cached[1]
    conn = _connect_ro(db_path)
    if conn is None:
        return None
    try:
        cols = _table_columns(conn, "sessions")
        if "id" not in cols:
            return None
        rev_expr = "COALESCE(s.transcript_revision, 0)" if "transcript_revision" in cols else "0"
        cnt_expr = "COALESCE(s.message_count, 0)" if "message_count" in cols else "0"
        act_parts = [c for c in ("s.last_activity_at", "s.ended_at", "s.started_at")
                     if c.split(".")[1] in cols]
        act_expr = f"COALESCE({', '.join(act_parts)}, 0)" if act_parts else "0"
        # Aggregate per-session message counts/max_id so direct message inserts
        # invalidate even if sessions.message_count or transcript_revision did not change.
        rows = conn.execute(
            f"SELECT s.id, {rev_expr} AS rev, {cnt_expr} AS scnt, {act_expr} AS act,"
            " COALESCE(m.mcnt, 0) AS mcnt, COALESCE(m.max_id, 0) AS max_id"
            " FROM sessions s"
            " LEFT JOIN ("
            "   SELECT session_id, COUNT(*) AS mcnt, MAX(id) AS max_id"
            "   FROM messages GROUP BY session_id"
            " ) m ON m.session_id = s.id"
        ).fetchall()
    except sqlite3.Error:
        return None
    finally:
        conn.close()

    mapping: dict[str, tuple[int, int]] = {}
    for row in rows:
        size_sig = int(row["rev"]) * 1_000_000 + int(row["scnt"]) + int(row["mcnt"]) + int(row["max_id"])
        mtime_ns = _ns(row["act"])
        mapping[str(row["id"])] = (size_sig, mtime_ns)
    _STAT_CACHE[db_path] = (sig, mapping)
    return mapping


def stat_session(path: str) -> tuple[int, int] | None:
    """Return a per-session (size_sig, mtime_ns) signature for a virtual Hermes path."""
    parts = _split_path(path)
    if parts is None:
        return None
    db_path, sid = parts
    mapping = _load_stat_map(db_path)
    if mapping is None:
        return None
    return mapping.get(sid)


def list_sessions(root: str) -> list[str]:
    db_path = Path(root) / _DB_NAME
    if not db_path.is_file():
        return []
    db_str = str(db_path)
    conn = _connect_ro(db_str)
    if conn is None:
        return []
    try:
        cols = _table_columns(conn, "sessions")
        if "id" not in cols:
            return []
        where_clauses = [
            "EXISTS (SELECT 1 FROM messages m WHERE m.session_id = sessions.id"
            " AND m.role != 'session_meta')"
        ]
        if not _include_cron() and "source" in cols:
            where_clauses.append("COALESCE(source, '') != 'cron'")
        act_parts = [c for c in ("last_activity_at", "ended_at", "started_at") if c in cols]
        order_expr = f"COALESCE({', '.join(act_parts)}, 0) DESC, id ASC" if act_parts else "id ASC"
        sql = f"SELECT id FROM sessions WHERE {' AND '.join(where_clauses)} ORDER BY {order_expr}"
        rows = conn.execute(sql).fetchall()
        return [f"{db_str}#{row['id']}" for row in rows]
    except sqlite3.Error:
        return []
    finally:
        conn.close()


def _row_get(row: sqlite3.Row, key: str, default=None):
    try:
        return row[key]
    except (IndexError, KeyError):
        return default


def _build_session_meta(row: sqlite3.Row, path: str) -> NormalizedSession:
    sid = str(row["id"])
    source = _row_get(row, "source") or None
    cwd = _row_get(row, "cwd") or None
    if isinstance(cwd, str) and not cwd.strip():
        cwd = None
    title = _row_get(row, "title") or None
    if isinstance(title, str):
        title = title.strip() or None
    started_at = _ms(_row_get(row, "started_at"))
    ended_at = _ms(
        _row_get(row, "last_activity_at")
        or _row_get(row, "ended_at")
        or _row_get(row, "started_at")
    )
    model = _row_get(row, "model") or None

    in_tok = _row_get(row, "input_tokens") or 0
    out_tok = _row_get(row, "output_tokens") or 0
    cache_read = _row_get(row, "cache_read_tokens") or 0
    tokens = None
    if in_tok or out_tok or cache_read:
        tokens = {
            "input_tokens": int(in_tok),
            "cached_input_tokens": int(cache_read),
            "output_tokens": int(out_tok),
            "total_tokens": int(in_tok) + int(out_tok),
        }

    tool_calls = _row_get(row, "tool_call_count") or 0
    api_calls = _row_get(row, "api_call_count") or 0
    counts = None
    if tool_calls or api_calls:
        counts = {
            "tool_calls": int(tool_calls),
            "api_calls": int(api_calls),
        }

    return NormalizedSession(
        session_id=sid,
        agent=agent_slug,
        source_path=path,
        workspace=cwd,
        title=title,
        started_at=started_at,
        ended_at=ended_at,
        model=model,
        tokens=tokens,
        counts=counts,
        channel=source,
    )


def _format_message_content(row: sqlite3.Row, role: str) -> str:
    content = _row_get(row, "content")
    text = content if isinstance(content, str) else ""
    if role == "assistant":
        raw_calls = _row_get(row, "tool_calls")
        if raw_calls:
            names: list[str] = []
            try:
                parsed = json.loads(raw_calls) if isinstance(raw_calls, str) else raw_calls
                if isinstance(parsed, list):
                    for call in parsed:
                        if isinstance(call, dict):
                            fn = call.get("function")
                            name = (fn.get("name") if isinstance(fn, dict) else None) or call.get("name")
                            if name:
                                names.append(f"[Tool: {name}]")
            except (TypeError, ValueError):
                pass
            if names:
                return "\n".join([text, *names] if text else names)
    elif role == "tool" and not text:
        tool_name = _row_get(row, "tool_name")
        if tool_name:
            return f"[Tool: {tool_name}]"
    return text


def _first_user_title(conn: sqlite3.Connection, sid: str) -> str | None:
    try:
        row = conn.execute(
            "SELECT content FROM messages WHERE session_id = ? AND role = 'user'"
            " AND content IS NOT NULL AND trim(content) != '' ORDER BY id ASC LIMIT 1",
            (sid,),
        ).fetchone()
    except sqlite3.Error:
        return None
    if not row or not row["content"]:
        return None
    first_line = str(row["content"]).strip().splitlines()[0].strip()
    return first_line[:100] if first_line else None


def parse_metadata(path: str) -> NormalizedSession | None:
    parts = _split_path(path)
    if parts is None:
        return None
    db_path, sid = parts
    conn = _connect_ro(db_path)
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        if row is None:
            return None
        has_msg = conn.execute(
            "SELECT 1 FROM messages WHERE session_id = ? AND role != 'session_meta' LIMIT 1",
            (sid,),
        ).fetchone()
        if has_msg is None:
            return None
        meta = _build_session_meta(row, path)
        if not meta.title:
            meta.title = _first_user_title(conn, sid)
        return meta
    except sqlite3.Error:
        return None
    finally:
        conn.close()


def parse_session(path: str) -> NormalizedSession | None:
    parts = _split_path(path)
    if parts is None:
        return None
    db_path, sid = parts
    conn = _connect_ro(db_path)
    if conn is None:
        return None
    try:
        row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        if row is None:
            return None
        session = _build_session_meta(row, path)
        msg_rows = conn.execute(
            "SELECT * FROM messages WHERE session_id = ? ORDER BY id ASC",
            (sid,),
        ).fetchall()
        messages: list[NormalizedMessage] = []
        user_count = 0
        assistant_count = 0
        for mrow in msg_rows:
            role = str(_row_get(mrow, "role") or "")
            if not role or role in _SKIP_ROLES:
                continue
            content = _format_message_content(mrow, role)
            ts = _ms(_row_get(mrow, "timestamp"))
            if ts is not None:
                session.started_at = min(session.started_at or ts, ts)
                session.ended_at = max(session.ended_at or ts, ts)
            if role == "user":
                user_count += 1
                if not session.title and content.strip():
                    session.title = content.strip().splitlines()[0].strip()[:100]
            elif role == "assistant":
                assistant_count += 1
            uid = _row_get(mrow, "message_uid") or str(_row_get(mrow, "id"))
            messages.append(NormalizedMessage(
                idx=len(messages),
                role=role,
                content=content,
                author=session.model if role == "assistant" else None,
                created_at=ts,
                uuid=str(uid) if uid is not None else None,
            ))
        if not messages:
            return None
        session.messages = messages
        if session.counts is None:
            session.counts = {}
        session.counts.setdefault("user_messages", user_count)
        session.counts.setdefault("assistant_messages", assistant_count)
        return session
    except sqlite3.Error:
        return None
    finally:
        conn.close()
