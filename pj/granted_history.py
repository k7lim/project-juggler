"""Audience-scoped history for the Yolobox host bridge."""

from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path

from . import compact, search
from .fs_store import _strip_tool_lines
from .session_store import get_store

_DIGEST = re.compile(r"[0-9a-f]{64}")
_SIGNED = re.compile(r"https?://[^\s<>]*[?&]x-amz-signature=", re.I)


def digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _policy(path):
    policy = json.loads(Path(path).read_text(encoding="utf-8"))
    if (
        not isinstance(policy, dict)
        or policy.keys() != {"tokens"}
        or not isinstance(policy["tokens"], dict)
    ):
        raise ValueError("invalid grant policy")
    return policy["tokens"]


def _grants(path, authorization):
    tokens = _policy(path)
    scheme, _, token = authorization.partition(" ")
    if (
        scheme.lower() != "bearer"
        or not token
        or not token.isascii()
        or any(c.isspace() for c in token)
    ):
        return None
    records = tokens.get(digest(token))
    if records is None:
        return None
    return _records(records)


def _records(records):
    if not isinstance(records, list):
        raise ValueError("invalid records")
    grants = {}
    for record in records:
        required = {"session_id", "source_path", "agent", "project", "messages"}
        if not isinstance(record, dict) or not required <= record.keys() <= required | {
            "title_sha256"
        }:
            raise ValueError("invalid grant")
        if not all(
            isinstance(record[k], str) and record[k] for k in required - {"messages"}
        ):
            raise ValueError("invalid identity")
        if (
            not Path(record["source_path"]).is_absolute()
            or record["session_id"] in grants
        ):
            raise ValueError("ambiguous identity")
        messages = record["messages"]
        if messages != "all" and not (
            isinstance(messages, list)
            and all(isinstance(m, str) and _DIGEST.fullmatch(m) for m in messages)
        ):
            raise ValueError("invalid message selection")
        if "title_sha256" in record and not _DIGEST.fullmatch(record["title_sha256"]):
            raise ValueError("invalid title selection")
        grants[record["session_id"]] = record
    return grants


def _excluded(full):
    if os.environ.get("YOLOBOX_PJ_ALLOW_DM_CHANNELS", "").strip().lower() in {
        "1",
        "true",
        "yes",
    }:
        return False
    allowed = {
        s.strip().lower()
        for s in os.environ.get("YOLOBOX_PJ_ALLOWED_CHANNELS", "").split(",")
    }
    private = {"telegram", "discord", "signal", "email"} - allowed
    workspace = full.get("workspace") or ""
    workspace_channel = workspace.partition(":")[2] if "/" not in workspace else ""
    return (
        full.get("channel") or ""
    ).strip().lower() in private or workspace_channel.strip().lower() in private


def _visible(grant):
    full = get_store().load_session_file(grant["source_path"], grant["agent"])
    if (
        not full
        or full.get("session_id") != grant["session_id"]
        or full.get("agent") != grant["agent"]
    ):
        return None
    if _excluded(full):
        return None
    messages = []
    allowed = grant["messages"]
    if allowed != "all":
        allowed = set(allowed)
    title = full.get("title") or ""
    if allowed != "all" and digest(title) != grant.get("title_sha256"):
        title = ""
    for message in full.get("messages", []):
        text = message.get("content")
        if not isinstance(text, str) or not text.strip() or _SIGNED.search(text):
            continue
        if allowed == "all" or digest(text) in allowed:
            messages.append({"role": message.get("role"), "content": text})
    return {
        "session_id": grant["session_id"],
        "agent": grant["agent"],
        "workspace": grant["project"],
        "started_at": full.get("started_at"),
        "title": "" if _SIGNED.search(title) else title,
        "messages": messages,
    }


def _classified(sessions, redact, model):
    def project(fn):
        out = []
        for session in sessions:
            title, cats = fn(session["title"]) if session["title"] else ("", [])
            messages = []
            for message in session["messages"]:
                content, sensitive = fn(message["content"])
                if not sensitive and content:
                    messages.append(
                        {**message, "idx": len(messages), "content": content}
                    )
            if cats:
                title = ""
            if messages or title:
                out.append({**session, "messages": messages, "title": title})
        return out

    return redact(project, model)[0]


def warm_grants(policy_path, require_classifier, redact):
    """Prime the process-local classifier without caching any audience projection."""
    model = require_classifier()
    seen = set()
    failed = 0
    for records in _policy(policy_path).values():
        for grant in _records(records).values():
            key = json.dumps(grant, sort_keys=True)
            if key in seen:
                continue
            seen.add(key)
            try:
                session = _visible(grant)
                if session:
                    _classified([session], redact, model)
            except Exception:
                failed += 1
    return failed


def _search(sessions, params):
    terms, mode, sort = params["terms"], params["match"], params["sort"]
    projects = {}
    title_hits, content_hits = [], []
    for session in sessions:
        path, title, messages = (
            session["workspace"],
            session["title"],
            session["messages"],
        )
        fields = [path, title, *(m["content"] for m in messages)]
        if not search._text_matches(" ".join(fields), terms, mode, None):
            continue
        projects[path] = {"name": path, "path": path}
        item = {k: session[k] for k in ("session_id", "agent", "title", "started_at")}
        item["path"] = path
        count = search._count_matches(title, terms, None)
        if count:
            title_hits.append({**item, "match_count": count})
        count = sum(search._count_matches(m["content"], terms, None) for m in messages)
        if count:
            snippet, idx, role = search._first_matching_message(messages, terms, None)
            content_hits.append(
                {
                    **item,
                    "snippet": snippet,
                    "msg_idx": idx,
                    "role": role,
                    "match_count": count,
                }
            )
    hits = [
        {**project, "match_fields": ["name"]}
        for project in projects.values()
        if search._text_matches(project["name"], terms, mode, None)
    ]
    seen = {hit["path"] for hit in hits}
    search._merge_session_hits(
        hits, seen, list(projects.values()), search._sort_hits(title_hits, sort)
    )
    search._merge_content_hits(
        hits,
        seen,
        list(projects.values()),
        search._sort_hits(content_hits, sort),
        terms,
        None,
    )
    search._dedupe_matching_sessions(hits)
    hits.sort(
        key=lambda h: search._sort_key(h, terms, sort, None), reverse=sort != "oldest"
    )
    offset = params["offset"]
    results = hits[offset : offset + params["limit"]]
    return {"ok": True, "results": results, "total": len(hits), "query": params}


def _chat(session, data, max_messages):
    roles = data.get("roles")
    if roles is not None and not (
        isinstance(roles, list) and all(isinstance(role, str) for role in roles)
    ):
        raise ValueError("roles")
    compact_mode = bool(data.get("compact"))
    if roles is None and compact_mode:
        roles = ["user", "assistant"]
    no_tools = compact_mode or data.get("no_tools", True)
    messages = []
    for m in session["messages"]:
        if (roles is not None and m["role"] not in roles) or (
            no_tools and m["role"] == "tool"
        ):
            continue
        text = _strip_tool_lines(m["content"]) if no_tools else m["content"]
        if text.strip():
            messages.append({**m, "content": text})
    total = len(messages)
    around = data.get("around")
    if around is not None:
        pos, window = int(around), min(int(data.get("window", 5)), max_messages // 2)
        if min(pos, window) < 0 or data.get("last") is not None:
            raise ValueError("window")
        if messages:
            mid = min(range(total), key=lambda i: abs(messages[i]["idx"] - pos))
            messages = messages[max(0, mid - window) : mid + window + 1][:max_messages]
    else:
        last = min(int(data.get("last", max_messages)), max_messages)
        if last < 0:
            raise ValueError("last")
        messages = messages[-last:] if last else []
    return {
        "ok": True,
        "session": {**session, "messages": messages},
        "total_messages": total if around is not None else len(messages),
    }


def serve(handler, policy_path, *, require_classifier, redact, serialize, max_messages):
    """Dispatch both endpoints without consulting any unrestricted result caches."""
    try:
        grants = _grants(policy_path, handler.headers.get("Authorization", ""))
    except (OSError, ValueError, TypeError):
        return handler._send_error(503, "scope", "history policy unavailable")
    if grants is None:
        return handler._send_error(401, "auth", "valid scoped bearer token required")
    if handler.command == "GET" and handler.path == "/healthz":
        try:
            require_classifier()
        except Exception:
            return handler._send_error(503, "classifier", "redaction unavailable")
        return handler._send(
            200, b'{"ok":true,"service":"yolobox-pj-query-server","scope":"grants"}'
        )
    if handler.command != "POST" or handler.path not in ("/chat", "/search"):
        return handler._send_error(404, "usage", "not found")
    data, err = handler._read_json_body()
    if err:
        return handler._send_error(*err)
    searching = handler.path == "/search"
    if searching:
        params, problem = handler._parse_search(data)
        if problem:
            return handler._send_error(400, "usage", problem)
        try:
            params["offset"] = int(data.get("offset", 0))
            if params["offset"] < 0:
                raise ValueError("offset")
        except (TypeError, ValueError, OverflowError):
            return handler._send_error(400, "usage", "offset must be nonnegative")
        chosen = [
            g
            for g in grants.values()
            if not params["project"]
            or params["project"].casefold() in g["project"].casefold()
        ]
    else:
        ident = data.get("session_id")
        if not isinstance(ident, str) or not ident:
            return handler._send_error(400, "usage", "session_id required")
        chosen = (
            [grants[ident]]
            if ident in grants
            else [g for sid, g in grants.items() if sid.startswith(ident)]
        )
    try:
        raw = [s for grant in chosen if (s := _visible(grant))]
    except Exception:
        return handler._send_error(503, "pj", "history unavailable")
    if searching:
        # Skip model calls when no granted text could match. Repeat the match
        # after redaction so a sensitive-only occurrence cannot produce a hit.
        raw = [
            s
            for s in raw
            if search._text_matches(
                " ".join(
                    [s["workspace"], s["title"], *(m["content"] for m in s["messages"])]
                ),
                params["terms"],
                params["match"],
                None,
            )
        ]
    try:
        model = require_classifier()
        sessions = _classified(raw, redact, model) if raw else []
    except Exception:
        return handler._send_error(503, "classifier", "redaction unavailable")
    if not searching and len(sessions) != 1:
        return handler._send_error(404, "pj", "session not found")
    try:
        envelope = (
            _search(sessions, params)
            if searching
            else _chat(sessions[0], data, max_messages)
        )
        if data.get("compact"):
            budget = (
                int(data["max_chars"]) if data.get("max_chars") is not None else None
            )
            if budget is not None and budget <= 0:
                raise ValueError("max_chars")
            envelope["compact"] = (
                compact.format_search(
                    envelope["results"], params["terms"], max_chars=budget
                )
                if searching
                else compact.format_chat(
                    envelope["session"],
                    total_messages=envelope["total_messages"],
                    max_chars=budget,
                )
            )
    except (ValueError, TypeError, OverflowError):
        return handler._send_error(400, "usage", "invalid query parameters")
    body, err = serialize(envelope)
    if err:
        return handler._send_error(413, "limit", err)
    return handler._send(200, body)
