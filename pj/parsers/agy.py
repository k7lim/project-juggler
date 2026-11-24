"""Antigravity CLI (agy) conversation transcripts.

agy writes one JSONL step log per conversation at
``<app>/brain/<conversation-id>/.system_generated/logs/transcript_full.jsonl``
(``transcript.jsonl`` is the same log with long fields truncated). The workspace
and generated title are not in the transcript; they come from the app's
``conversation_summaries.db``, opened read-only. Thinking and the
``<ADDITIONAL_METADATA>`` agy appends to prompts are omitted.

The older Antigravity desktop app stores conversations as protobuf only, so
its history is not parsed here.
"""
from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime
from pathlib import Path
from urllib.parse import unquote, urlparse
from urllib.request import pathname2url

from .base import NormalizedMessage, NormalizedSession

agent_slug = "agy"

_TRANSCRIPTS = ("transcript_full.jsonl", "transcript.jsonl")
_USER_REQUEST = re.compile(r"<USER_REQUEST>\n?(.*?)\n?</USER_REQUEST>", re.S)
_ROLES = {"USER_INPUT": "user", "PLANNER_RESPONSE": "assistant",
          "GENERIC": "tool", "SYSTEM_MESSAGE": "system"}


def detect_roots() -> list[str]:
    root = Path.home() / ".gemini/antigravity-cli/brain"
    return [str(root.resolve())] if root.is_dir() else []


def list_sessions(root: str) -> list[str]:
    paths = []
    for conversation in Path(root).iterdir():
        logs = conversation / ".system_generated" / "logs"
        for name in _TRANSCRIPTS:
            if (logs / name).is_file():
                paths.append(str(logs / name))
                break
    return sorted(paths)


def _ms(value) -> int | None:
    try:
        return int(datetime.fromisoformat(value.replace("Z", "+00:00")).timestamp() * 1000)
    except (AttributeError, ValueError, OverflowError, OSError):
        return None


def _summary(app_dir: Path, sid: str) -> tuple[str | None, str | None]:
    """(workspace, title) from agy's summaries DB, or Nones when unavailable."""
    db_path = app_dir / "conversation_summaries.db"
    if not db_path.is_file():
        return None, None
    try:
        db = sqlite3.connect(f"file:{pathname2url(str(db_path))}?mode=ro", uri=True)
        try:
            row = db.execute("SELECT title, preview, workspace_uris FROM conversation_summaries"
                             " WHERE conversation_id = ?", (sid,)).fetchone()
        finally:
            db.close()
    except sqlite3.Error:
        return None, None
    if row is None:
        return None, None
    title, preview, uris = row
    workspace = None
    try:
        for uri in json.loads(uris or "[]"):
            parsed = urlparse(uri)
            if parsed.scheme == "file":
                workspace = unquote(parsed.path)
                break
    except (TypeError, ValueError):
        pass
    return workspace, (title or preview or None)


def _content(step: dict, role: str) -> str:
    text = step.get("content") if isinstance(step.get("content"), str) else ""
    if role == "user":
        match = _USER_REQUEST.search(text)
        return (match.group(1) if match else text).strip()
    if role == "assistant":
        tools = [f"[Tool: {call.get('name', '?')}]" for call in step.get("tool_calls") or []
                 if isinstance(call, dict)]
        return "\n".join([text, *tools] if text else tools)
    return text


def parse_session(path: str) -> NormalizedSession | None:
    transcript = Path(path)
    sid = transcript.parents[2].name
    session = NormalizedSession(session_id=sid, agent=agent_slug, source_path=path)
    tokens = dict.fromkeys(("input_tokens", "cached_input_tokens", "output_tokens"), 0)
    counts = dict.fromkeys(("user_messages", "assistant_messages", "tool_calls", "api_calls"), 0)
    first_prompt = None
    try:
        with open(path, encoding="utf-8", errors="replace") as stream:
            for line in stream:
                try:
                    step = json.loads(line)
                except json.JSONDecodeError:
                    continue  # Includes a partially written final step.
                if not isinstance(step, dict):
                    continue
                role = _ROLES.get(step.get("type"))
                if role is None:
                    continue
                ts = _ms(step.get("created_at"))
                if ts is not None:
                    session.started_at = min(session.started_at or ts, ts)
                    session.ended_at = max(session.ended_at or ts, ts)
                if role == "user":
                    counts["user_messages"] += 1
                elif role == "assistant":
                    counts["assistant_messages"] += 1
                    counts["api_calls"] += 1
                    counts["tool_calls"] += len(step.get("tool_calls") or [])
                    session.model = step.get("model") or session.model
                    cached = step.get("cache_read_tokens") or 0
                    tokens["input_tokens"] += (step.get("input_tokens") or 0) + cached
                    tokens["cached_input_tokens"] += cached
                    tokens["output_tokens"] += step.get("output_tokens") or 0
                text = _content(step, role)
                if not text:
                    continue
                if role == "user" and first_prompt is None:
                    first_prompt = text.split("\n", 1)[0][:100]
                session.messages.append(NormalizedMessage(
                    idx=len(session.messages), role=role, content=text,
                    author=step.get("model"), created_at=ts))
    except OSError:
        return None
    if counts["api_calls"]:
        tokens["total_tokens"] = tokens["input_tokens"] + tokens["output_tokens"]
        session.tokens = tokens
    session.counts = counts
    session.workspace, title = _summary(transcript.parents[4], sid)
    session.title = title or first_prompt
    return session


def parse_metadata(path: str) -> NormalizedSession | None:
    # Transcripts are small step logs; reuse the full parse for exact totals.
    session = parse_session(path)
    if session is not None:
        session.messages = []
    return session
