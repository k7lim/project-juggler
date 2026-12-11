"""Remote read client for PJ_REMOTE_URL (bearer-authenticated host query server)."""
from __future__ import annotations

import json
import os
import socket
import urllib.error
import urllib.request
from pathlib import Path


def remote_url() -> str | None:
    url = os.environ.get("PJ_REMOTE_URL", "").strip().rstrip("/")
    return url or None


def is_remote() -> bool:
    return remote_url() is not None


def _remote_token() -> str | None:
    tok = os.environ.get("PJ_REMOTE_TOKEN", "").strip()
    if tok:
        return tok
    path = os.environ.get("PJ_REMOTE_TOKEN_FILE", "").strip()
    if path:
        try:
            text = Path(path).expanduser().read_text(encoding="utf-8").strip()
            return text or None
        except OSError:
            return None
    return None


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def _post(endpoint: str, payload: dict, *, timeout: float = 30.0) -> dict:
    base = remote_url()
    if not base:
        raise RuntimeError("PJ_REMOTE_URL is not configured")
    headers = {"Content-Type": "application/json"}
    token = _remote_token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(
        f"{base}{endpoint}",
        data=json.dumps(payload).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (TimeoutError, socket.timeout) as exc:
        raise RuntimeError(f"remote {endpoint} timed out after {timeout:g}s") from exc
    except urllib.error.HTTPError as exc:
        try:
            raw = exc.read().decode("utf-8", errors="replace")
        except (TimeoutError, socket.timeout) as read_error:
            raise RuntimeError(f"remote {endpoint} timed out after {timeout:g}s") from read_error
        try:
            body = json.loads(raw)
            msg = body.get("error") or f"HTTP {exc.code}"
        except ValueError:
            msg = raw.strip() or f"HTTP {exc.code}"
        raise RuntimeError(f"remote {endpoint} failed ({exc.code}): {msg}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (TimeoutError, socket.timeout)):
            raise RuntimeError(f"remote {endpoint} timed out after {timeout:g}s") from exc
        raise RuntimeError(f"remote {endpoint} unreachable: {exc.reason}") from exc


def search(
    query: list[str],
    *,
    limit: int = 20,
    sort: str = "newest",
    project: str | None = None,
    match: str = "any",
    compact: bool = False,
    max_chars: int | None = None,
) -> dict:
    for term in query:
        if _has_control_chars(term):
            raise ValueError("query contains control characters")
    if project and _has_control_chars(project):
        raise ValueError("project contains control characters")

    payload: dict = {
        "query": query,
        "limit": limit,
        "sort": sort,
        "match": match,
    }
    if project:
        payload["project"] = project
    if compact:
        payload["compact"] = True
    if max_chars is not None:
        payload["max_chars"] = max_chars
    return _post("/search", payload)


def chat(
    session_id: str,
    *,
    last: int | None = None,
    around: int | None = None,
    window: int = 5,
    no_tools: bool = False,
    roles: set[str] | None = None,
    compact: bool = False,
    max_chars: int | None = None,
) -> dict:
    if _has_control_chars(session_id) or any(c in session_id for c in "?#%"):
        raise ValueError("session_id contains invalid characters")

    payload: dict = {
        "session_id": session_id,
        "no_tools": no_tools or compact,
    }
    if last is not None:
        payload["last"] = last
    if around is not None:
        payload["around"] = around
        payload["window"] = window
    if roles is not None:
        payload["roles"] = sorted(roles)
    if compact:
        payload["compact"] = True
    if max_chars is not None:
        payload["max_chars"] = max_chars
    return _post("/chat", payload)
