"""Token-budgeted plain-text/markdown renderers for --compact and --max-chars."""
from __future__ import annotations

from . import envelope
from . import search as search_mod


def truncate_text(text: str, max_chars: int) -> str:
    """Hard-cap text to at most max_chars characters, preferring a line break."""
    if max_chars <= 0:
        return ""
    if len(text) <= max_chars:
        return text

    marker = f"\n...[truncated at {max_chars} chars]"
    if len(marker) >= max_chars:
        marker = "...[truncated]"
    if len(marker) >= max_chars:
        return text[:max_chars]

    budget = max_chars - len(marker)
    chunk = text[:budget]
    # Prefer cutting at a newline in the final 25% of the budget so lines stay intact.
    nl = chunk.rfind("\n")
    if nl >= int(budget * 0.75):
        chunk = chunk[:nl]
    return chunk.rstrip() + marker


def _agent_tag(item: dict) -> str:
    agent = item.get("agent") or "?"
    node = item.get("node")
    channel = item.get("channel")
    if node:
        agent = f"{agent}@{node}"
    if channel:
        agent = f"{agent}:{channel}"
    return agent


def _date_tag(item: dict) -> str:
    ts = item.get("ended_at") or item.get("started_at") or ""
    return str(ts)[:10] if ts else ""


def _collapse(text: str, limit: int = 240) -> str:
    collapsed = " ".join(str(text).split())
    if len(collapsed) > limit:
        return collapsed[: limit - 3].rstrip() + "..."
    return collapsed


def format_search(
    results: list[dict],
    query: str | list[str],
    *,
    regex: bool = False,
    max_chars: int | None = None,
) -> str:
    """Render search results as compact plain-text/markdown with zero JSON envelope bloat."""
    label = " ".join(query) if isinstance(query, list) else query
    lines: list[str] = [f'search: "{label}" ({len(results)} result(s))']

    if not results:
        if not regex and search_mod.looks_like_regex(query):
            lines.append(f"hint: {search_mod.regex_hint(query)} --compact")
        text = "\n".join(lines)
        return truncate_text(text, max_chars) if max_chars is not None else text

    for proj in results:
        name = proj.get("name") or "?"
        path = proj.get("path") or ""
        header = f"## {name}"
        if path and path != name:
            header += f" ({path})"
        lines.append("")
        lines.append(header)

        sessions = proj.get("matching_sessions") or []
        if sessions:
            for s in sessions:
                sid = str(s.get("session_id") or "")
                tag = _agent_tag(s)
                date = _date_tag(s)
                msg_idx = s.get("msg_idx")
                idx_part = f" #{msg_idx}" if msg_idx is not None else ""
                date_part = f" {date}" if date else ""
                body = s.get("snippet") if s.get("match_type") == "content" and s.get("snippet") else s.get("title") or "(untitled)"
                lines.append(f"- {sid} [{tag}]{date_part}{idx_part}: {_collapse(body)}")
        else:
            fields = ", ".join(proj.get("match_fields") or [])
            if fields:
                lines.append(f"- match: {fields}")
            note = proj.get("latest_note")
            if note:
                lines.append(f"- note: {_collapse(note)}")
            for snip in (proj.get("snippets") or [])[:2]:
                lines.append(f"- {_collapse(snip)}")
            for title in (proj.get("matching_titles") or [])[:2]:
                if title:
                    lines.append(f"- {_collapse(title)}")

    text = "\n".join(lines)
    return truncate_text(text, max_chars) if max_chars is not None else text


def format_chat(
    data: dict,
    *,
    total_messages: int | None = None,
    max_chars: int | None = None,
) -> str:
    """Render a session conversation as compact plain-text/markdown."""
    title = data.get("title") or "(untitled)"
    messages = data.get("messages") or []
    total = total_messages if total_messages is not None else len(messages)

    meta_parts = [f"session={data.get('session_id', '?')}"]
    if data.get("agent"):
        meta_parts.append(f"agent={data['agent']}")
    if data.get("node"):
        meta_parts.append(f"node={data['node']}")
    if data.get("channel"):
        meta_parts.append(f"channel={data['channel']}")
    if data.get("model"):
        meta_parts.append(f"model={data['model']}")
    date = _date_tag(data)
    if date:
        meta_parts.append(f"date={date}")
    meta_parts.append(f"messages={len(messages)}/{total}")

    lines: list[str] = [f"# {title}", " ".join(meta_parts)]

    for pos, msg in enumerate(messages):
        idx = msg.get("idx", pos)
        role = msg.get("role", "?")
        branch = msg.get("branch")
        suffix = " (abandoned)" if branch == "abandoned" else ""
        lines.append("")
        lines.append(f"[#{idx} {role}{suffix}]")
        content = (msg.get("content") or "").strip()
        if content:
            lines.append(content)

    text = "\n".join(lines)
    return truncate_text(text, max_chars) if max_chars is not None else text


def trim_json_envelope(env: dict, max_chars: int) -> str:
    """Serialize an envelope to JSON, trimming payload items if needed to fit max_chars."""
    rendered = envelope.to_json(env)
    if len(rendered) <= max_chars:
        return rendered

    data = env.get("data")
    meta = dict(env.get("meta") or {})
    meta["truncated"] = True

    if isinstance(data, list):
        kept = list(data)
        while kept:
            candidate = envelope.to_json({"success": env.get("success", True), "data": kept, "meta": meta})
            if len(candidate) <= max_chars:
                return candidate
            kept.pop()
        return envelope.to_json({"success": env.get("success", True), "data": [], "meta": meta})

    if isinstance(data, dict) and isinstance(data.get("messages"), list):
        trimmed_data = dict(data)
        msgs = [dict(m) for m in data["messages"]]
        while msgs:
            trimmed_data["messages"] = msgs
            candidate = envelope.to_json({"success": env.get("success", True), "data": trimmed_data, "meta": meta})
            if len(candidate) <= max_chars:
                return candidate
            # If only one message remains, truncate its content to fit.
            if len(msgs) == 1:
                content = str(msgs[0].get("content") or "")
                excess = len(candidate) - max_chars + 16
                if len(content) > excess:
                    msgs[0]["content"] = content[: max(0, len(content) - excess)] + "...[truncated]"
                    candidate2 = envelope.to_json(
                        {"success": env.get("success", True), "data": trimmed_data, "meta": meta}
                    )
                    if len(candidate2) <= max_chars:
                        return candidate2
                msgs.pop()
            else:
                msgs.pop()
        trimmed_data["messages"] = []
        return envelope.to_json({"success": env.get("success", True), "data": trimmed_data, "meta": meta})

    return rendered
