"""Antigravity desktop app conversations, from what it leaves readable.

The desktop app stores each conversation as an encrypted protobuf at
``~/.gemini/antigravity/conversations/<id>.pb``, so the transcript itself is
out of reach. Two readable sources describe it instead:

* ``~/.gemini/antigravity/brain/<id>/*.md``: the documents the agent wrote
  (task lists, plans, walkthroughs, reports), each with a ``.metadata.json``
  holding its summary and ``updatedAt``. ``.resolved*`` revisions are skipped.
* The app's VS Code state DB, key ``antigravityUnifiedStateSync.trajectorySummaries``:
  base64 protobuf mapping conversation id to title, created and modified
  times, workspace URIs and the agent's latest ``notify_user`` message.

The ``.pb`` file is the session path because it changes on every turn, which
is what the index's stat signature needs. For the CLI's JSONL transcripts see
agy.py.
"""
from __future__ import annotations

import base64
import functools
import json
import os
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import pathname2url

from .base import NormalizedMessage, NormalizedSession

agent_slug = "antigravity"

_SUMMARY_KEY = "antigravityUnifiedStateSync.trajectorySummaries"


def detect_roots() -> list[str]:
    root = Path.home() / ".gemini/antigravity/conversations"
    return [str(root.resolve())] if root.is_dir() else []


def list_sessions(root: str) -> list[str]:
    try:
        return sorted(str(p) for p in Path(root).iterdir() if p.suffix == ".pb" and p.is_file())
    except OSError:
        return []


# --- minimal protobuf wire decoding ---

def _varint(buf: bytes, i: int) -> tuple[int, int]:
    result = shift = 0
    while True:
        byte = buf[i]
        i += 1
        result |= (byte & 0x7F) << shift
        shift += 7
        if byte < 0x80:
            return result, i


def _fields(buf: bytes) -> list[tuple[int, int, object]]:
    """(field number, wire type, value) triples; raises on malformed input."""
    out, i = [], 0
    while i < len(buf):
        key, i = _varint(buf, i)
        number, wire = key >> 3, key & 7
        if wire == 0:
            value, i = _varint(buf, i)
        elif wire == 2:
            size, i = _varint(buf, i)
            value = buf[i:i + size]
            if len(value) != size:
                raise ValueError("truncated field")
            i += size
        elif wire == 1:
            value, i = buf[i:i + 8], i + 8
        elif wire == 5:
            value, i = buf[i:i + 4], i + 4
        else:
            raise ValueError(f"unsupported wire type {wire}")
        out.append((number, wire, value))
    return out


def _first(fields, number: int, wire: int = 2):
    return next((v for n, w, v in fields if n == number and w == wire), None)


def _timestamp_ms(buf) -> int | None:
    if not isinstance(buf, bytes):
        return None
    try:
        parts = _fields(buf)
    except (ValueError, IndexError):
        return None
    seconds = _first(parts, 1, 0)
    nanos = _first(parts, 2, 0) or 0
    return seconds * 1000 + nanos // 1_000_000 if seconds else None


def _latest_notify(buf) -> str | None:
    """The agent's latest notify_user message, from summary field 12.1.5.4."""
    try:
        step = _first(_fields(_first(_fields(buf), 1)), 5)
        call = _fields(_first(_fields(step), 4))
        if _first(call, 2) != b"notify_user":
            return None
        message = json.loads(_first(call, 3).decode("utf-8")).get("Message")
    except (TypeError, ValueError, IndexError, AttributeError):
        return None
    return message.strip() if isinstance(message, str) and message.strip() else None


def _decode_summary(raw: bytes) -> dict:
    parts = _fields(raw)
    title = _first(parts, 1)
    workspace = None
    uris = _first(parts, 9)
    if uris is not None:
        uri = _first(_fields(uris), 1)
        if uri:
            parsed = urlparse(uri.decode("utf-8", "replace"))
            if parsed.scheme == "file" and parsed.path not in ("", "/"):
                workspace = unquote(parsed.path)
    return {
        "title": title.decode("utf-8", "replace") if title else None,
        "created": _timestamp_ms(_first(parts, 7)),
        "modified": _timestamp_ms(_first(parts, 3)),
        "workspace": workspace,
        "notify": _latest_notify(_first(parts, 12)),
    }


def _state_db() -> Path:
    return Path.home() / "Library/Application Support/Antigravity/User/globalStorage/state.vscdb"


@functools.lru_cache(maxsize=4)
def _summaries_at(db_path: str, _mtime_ns: int) -> dict[str, dict]:
    try:
        db = sqlite3.connect(f"file:{pathname2url(db_path)}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT value FROM ItemTable WHERE key = ?", (_SUMMARY_KEY,)).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return {}
    if not row or not row[0]:
        return {}
    try:
        value = row[0]
        outer = _fields(base64.b64decode(value if isinstance(value, (bytes, str)) else b""))
    except (ValueError, IndexError):
        return {}
    summaries = {}
    for number, wire, entry in outer:
        if number != 1 or wire != 2:
            continue
        try:
            entry_fields = _fields(entry)
            sid = _first(entry_fields, 1).decode("utf-8")
            encoded = _first(_fields(_first(entry_fields, 2)), 1)
            summaries[sid] = _decode_summary(base64.b64decode(encoded))
        except (ValueError, IndexError, TypeError, AttributeError, UnicodeDecodeError):
            continue
    return summaries


def _summaries() -> dict[str, dict]:
    path = _state_db()
    try:
        mtime = path.stat().st_mtime_ns
    except OSError:
        return {}
    return _summaries_at(str(path), mtime)


def _iso_ms(value) -> int | None:
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def _documents(brain: Path) -> list[tuple[int | None, str, str]]:
    """(updated ms, name, text) for each current document in a brain dir."""
    docs = []
    try:
        paths = sorted(p for p in brain.iterdir() if p.suffix == ".md" and p.is_file())
    except OSError:
        return []
    for path in paths:
        try:
            text = path.read_text(encoding="utf-8", errors="replace").strip()
        except OSError:
            continue
        updated = None
        try:
            meta = json.loads(path.with_name(path.name + ".metadata.json").read_text())
            updated = _iso_ms(meta.get("updatedAt"))
        except (OSError, ValueError, AttributeError):
            pass
        if updated is None:
            try:
                updated = path.stat().st_mtime_ns // 1_000_000
            except OSError:
                pass
        if text:
            docs.append((updated, path.name, text))
    docs.sort(key=lambda d: (d[0] is None, d[0] or 0, d[1]))
    return docs


def _parse(path: str, with_messages: bool) -> NormalizedSession | None:
    pb = Path(path)
    try:
        pb_mtime = pb.stat().st_mtime_ns // 1_000_000
    except OSError:
        return None
    sid = pb.stem
    summary = _summaries().get(sid, {})
    session = NormalizedSession(session_id=sid, agent=agent_slug, source_path=path,
                                workspace=summary.get("workspace"), title=summary.get("title"))
    docs = _documents(pb.parent.parent / "brain" / sid)
    times = [t for t in (summary.get("created"), summary.get("modified"), pb_mtime,
                         *(d[0] for d in docs)) if t]
    session.started_at = summary.get("created") or min(times)
    session.ended_at = max(times)
    if session.title is None and docs:
        session.title = docs[0][2].split("\n", 1)[0].lstrip("# ").strip()[:100] or None
    session.counts = {"documents": len(docs)}
    if not with_messages:
        return session
    for updated, name, text in docs:
        session.messages.append(NormalizedMessage(
            idx=len(session.messages), role="assistant", content=f"[{name}]\n{text}",
            created_at=updated))
    if summary.get("notify"):
        session.messages.append(NormalizedMessage(
            idx=len(session.messages), role="assistant", content=summary["notify"],
            created_at=summary.get("modified")))
    return session


def parse_session(path: str) -> NormalizedSession | None:
    return _parse(path, with_messages=True)


def parse_metadata(path: str) -> NormalizedSession | None:
    return _parse(path, with_messages=False)
