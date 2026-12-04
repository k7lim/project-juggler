from __future__ import annotations

import argparse
import contextlib
import io
import sys
import time

from . import __version__
from . import annotate, compact, discover, envelope, pretty, remote, resume, runtime_ports, schedule
from . import search as search_mod
from .project_sessions import project_session_data, resolve_project_detail
from .session_store import get_store

SEARCH_HELP = """\
Search examples:
  pj search sport --pretty
  pj search --here sport --pretty
  pj search football soccer --pretty
  pj search football soccer --match all --project epic-odds --pretty
  pj search 'foot(ball)?|soccer' --regex --project epic-odds --pretty
  pj search sport --sort relevance --pretty
  pj search soccer --sort oldest --pretty

Query strategy:
  Separate words are separate terms. Use this for exploratory agent searches.
  A quoted multi-word query is an exact substring phrase and can miss related sessions.
  Use --project to search within one project before broadening.
  Use --here to infer --project from the current working directory.
  Use --match all when every term must appear; default is --match any.
  Use --regex for alternatives, stems, and spelling variants.
"""


# --- Usage hints (shown when required args are missing) ---

_USAGE = {
    "show": """\
Usage: pj show <project> [--pretty] [--sessions N]

  Drill into a project — sessions, notes, resume command.
  <project> is a name, path, or ID prefix from `pj list`.

  Examples:
    pj show hermes --pretty
    pj show 0b66 --sessions 20

  Journey: pj list → pj show <project> → pj chat <session_id>""",

    "chat": """\
Usage: pj chat <session_id> [--pretty|--compact] [--no-tools] [--roles ROLES] [--last N | --around IDX [--window N]] [--max-chars N]

  Display a full session conversation or a bounded message window.
  <session_id> is from `pj show <project>` or `pj search` output.

  Examples:
    pj chat 2af1c985 --pretty
    pj chat 2af1c985 --around 42 --window 5 --compact
    pj chat 2af1c985 --compact --max-chars 4000
    pj chat 2af1c985 --pretty --no-tools --last 10
    pj chat 2af1c985 --roles user,assistant
    pj chat 2af1c985 --all-branches --pretty

  Journey: pj list → pj show <project> → pj chat <session_id>""",

    "chats": """\
Usage: pj chats [project] [--here] [--pretty] [--limit N]

  List chats/sessions for a project. With no project, uses the current directory.

  Examples:
    pj chats --here --pretty
    pj chats myproject --limit 50
    pj chat list --here --pretty

  Journey: pj chats --here → pj chat <session_id>""",

    "search": """\
Usage: pj search <query...> [--pretty|--compact] [--max-chars N] [--limit N] [--sort newest|relevance|oldest] [--regex]

  Search projects and session content by keyword.

""" + SEARCH_HELP,

    "resume": """\
Usage: pj resume <project>

  Output cd + agent-specific resume command for the most recent session.
  <project> is a name, path, or ID prefix from `pj list`.

  Examples:
    pj resume hermes
    eval $(pj resume hermes)    # resume directly""",

    "note": """\
Usage: pj note <project> <text>

  Add a free-text note to a project.
  <project> is a name, path, or ID prefix from `pj list`.

  Examples:
    pj note hermes "blocked on API key"
    pj note 0b66 "cache bug fixed, needs tests" """,

    "prioritize": """\
Usage: pj prioritize <project> <level>

  Set project priority. <level> is high, medium, low, or none.

  Examples:
    pj prioritize hermes high
    pj prioritize 0b66 none""",

    "tag": """\
Usage: pj tag <project> <tag>

  Add a tag to a project.

  Examples:
    pj tag hermes research
    pj tag 0b66 hackathon""",

    "archive": """\
Usage: pj archive <project>

  Archive a project (excludes from recommendations).

  Examples:
    pj archive hermes
    pj archive 0b66""",
}


def _missing_arg(command: str) -> None:
    """Print educational usage hint and exit."""
    hint = _USAGE.get(command)
    if hint:
        print(hint, file=sys.stderr)
    sys.exit(1)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pj",
        description="Project Juggler — scheduler for human attention",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command")

    ls = sub.add_parser("list", help="List projects with derived state")
    ls.add_argument("--pretty", action="store_true", help="Human-readable table output")
    ls.add_argument(
        "--state",
        choices=["active", "stale", "dormant", "blocked", "archived"],
        help="Filter by state",
    )
    ls.add_argument(
        "--sort",
        choices=["last-active", "priority", "name"],
        default="last-active",
        help="Sort order (default: last-active)",
    )
    ls.add_argument("--tag", help="Filter by tag")
    ls.add_argument("--detail", action="store_true", help="Include hours, models, first session (slower)")
    ls.add_argument("--limit", type=int, default=20, help="Max results (default: 20)")
    ls.add_argument("--offset", type=int, default=0, help="Skip N results (default: 0)")

    note_p = sub.add_parser("note", help="Add a free-text note to a project")
    note_p.add_argument("project", nargs="?", help="Project name, path, or ID prefix")
    note_p.add_argument("text", nargs="?", help="Note text")

    pri = sub.add_parser("prioritize", help="Set project priority")
    pri.add_argument("project", nargs="?", help="Project name, path, or ID prefix")
    pri.add_argument("level", nargs="?", choices=["high", "medium", "low", "none"], help="Priority level")

    arc = sub.add_parser("archive", help="Archive a project")
    arc.add_argument("project", nargs="?", help="Project name, path, or ID prefix")

    tag_p = sub.add_parser("tag", help="Add a tag to a project")
    tag_p.add_argument("project", nargs="?", help="Project name, path, or ID prefix")
    tag_p.add_argument("tag_name", nargs="?", help="Tag name")

    next_p = sub.add_parser("next", help="What to work on next (scored recommendations)")
    next_p.add_argument("--limit", type=int, default=5, help="Max results (default: 5)")
    next_p.add_argument("--pretty", action="store_true", help="Human-readable output")

    # "show" is the primary name; "status" kept as alias
    show = sub.add_parser("show", help="Drill into a project: sessions, notes, resume cmd")
    show.add_argument("project", nargs="?", help="Project name, path, or ID prefix")
    show.add_argument("--pretty", action="store_true", help="Human-readable output")
    show.add_argument("--sessions", type=int, default=10, help="Max sessions to show (default: 10)")

    res = sub.add_parser("resume", help="Output cd + agent-specific resume command for most recent session")
    res.add_argument("project", nargs="?", help="Project name, path, or ID prefix")

    srch = sub.add_parser(
        "search",
        help="Search projects by keyword",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=SEARCH_HELP,
    )
    srch.add_argument("query", nargs="*", help="Search query term(s)")
    srch.add_argument("--limit", type=int, default=20, help="Max results (default: 20)")
    srch.add_argument(
        "--sort",
        choices=["newest", "relevance", "oldest"],
        default="newest",
        help="Sort order: newest, relevance, or oldest (default: newest)",
    )
    srch.add_argument("--project", help="Restrict search to project name, path, or ID prefix")
    srch.add_argument(
        "--here",
        action="store_true",
        help="Restrict search to the discovered project containing the current directory",
    )
    srch.add_argument(
        "--match",
        choices=["any", "all"],
        default="any",
        help="For multiple terms, match any term or require all terms (default: any)",
    )
    srch.add_argument("--regex", action="store_true", help="Treat query terms as regular expressions")
    srch.add_argument("--pretty", action="store_true", help="Human-readable output")
    srch.add_argument("--compact", action="store_true", help="Tight plain-text/markdown output (zero JSON envelope)")
    srch.add_argument("--max-chars", type=int, default=None, help="Cap total output to at most N characters")

    chat_p = sub.add_parser("chat", help="Display a full session conversation")
    chat_p.add_argument("session_id", nargs="?", help="Session ID or prefix (from `pj show` output)")
    chat_p.add_argument("--pretty", action="store_true", help="Render as markdown")
    chat_p.add_argument(
        "--compact", action="store_true",
        help="Tight plain-text/markdown output (defaults to --no-tools --roles user,assistant)",
    )
    chat_p.add_argument("--max-chars", type=int, default=None, help="Cap total output to at most N characters")
    chat_p.add_argument(
        "--all-branches", action="store_true",
        help="Show all branches including abandoned forks",
    )
    chat_p.add_argument(
        "--no-tools", action="store_true",
        help="Strip tool calls and tool results",
    )
    chat_p.add_argument(
        "--roles", type=str, default=None,
        help="Comma-separated roles to include (e.g. user,assistant)",
    )
    chat_p.add_argument("--limit", type=int, default=None, help="Max messages")
    chat_p.add_argument("--offset", type=int, default=0, help="Skip first N messages")
    chat_p.add_argument("--last", type=int, default=None, help="Show only last N messages")
    chat_p.add_argument(
        "--around", type=int, default=None,
        help="Center message window around msg_idx (from `pj search`)",
    )
    chat_p.add_argument(
        "--window", type=int, default=5,
        help="Messages before and after --around (default: 5)",
    )

    chats_p = sub.add_parser("chats", help="List chats/sessions for a project")
    chats_p.add_argument("project", nargs="?", help="Project name, path, or ID prefix")
    chats_p.add_argument(
        "--here",
        action="store_true",
        help="List chats for the discovered project containing the current directory",
    )
    chats_p.add_argument("--pretty", action="store_true", help="Human-readable output")
    chats_p.add_argument("--limit", type=int, default=20, help="Max sessions to show (default: 20)")

    ports_p = sub.add_parser("ports", help="Discover local listening TCP ports")
    ports_p.add_argument("--project", help="Filter to project name, path, or ID prefix")
    ports_p.add_argument("--pretty", action="store_true", help="Human-readable table output")

    index_p = sub.add_parser("index", help="Build or inspect the opt-in session index")
    index_sub = index_p.add_subparsers(dest="index_action", required=True)
    refresh_p = index_sub.add_parser("refresh", help="Bring the session index up to date")
    refresh_p.add_argument("--verify", action="store_true",
                           help="Also compare a sample of indexed sessions with fresh parses and repair")
    refresh_p.add_argument("--pretty", action="store_true", help="Human-readable output")
    istatus_p = index_sub.add_parser("status", help="Describe the session index file (no parsing)")
    istatus_p.add_argument("--pretty", action="store_true", help="Human-readable output")

    census_p = sub.add_parser("census", help="Generate or serve the project census dashboard")
    census_p.add_argument(
        "census_action",
        nargs="?",
        choices=["serve", "start", "status", "stop"],
        help="serve in foreground, start in background, inspect status, or stop the server",
    )
    census_p.add_argument("--limit", type=int, default=10000, help="Max projects (default: 10000)")
    census_p.add_argument(
        "--include-ports",
        action="store_true",
        help="Include matching local runtime ports in census rows",
    )
    census_p.add_argument("--host", default="127.0.0.1", help="Serve host (default: 127.0.0.1)")
    census_p.add_argument(
        "--port",
        type=int,
        default=None,
        help="Serve port (default: first free port from 8765 upward)",
    )
    census_p.add_argument(
        "--check-interval",
        type=int,
        default=60,
        help="Seconds between session signature checks while serving (default: 60)",
    )

    return parser


def _resolve_project_arg(project: str | None, *, here: bool = False, source: str = "project") -> dict:
    if here and project:
        env = envelope.err("Use either a project or --here, not both", source=source)
        print(envelope.to_json(env))
        sys.exit(1)

    if here or not project:
        current_project = discover.resolve_project_for_cwd()
        if current_project is None:
            env = envelope.err("Current directory is not inside a discovered project", source=source)
            print(envelope.to_json(env))
            sys.exit(1)
        return current_project

    resolved = discover.resolve_project(project)
    if resolved is None:
        env = envelope.err(f"No project matching {project!r}", source=source)
        print(envelope.to_json(env))
        sys.exit(1)
    return resolved


def _cmd_list(args: argparse.Namespace) -> None:
    start = time.monotonic()
    projects, total = discover.discover(
        state_filter=args.state,
        tag_filter=args.tag,
        sort=args.sort,
        limit=args.limit,
        offset=args.offset,
        detail=args.detail,
    )
    latency_ms = int((time.monotonic() - start) * 1000)

    if args.pretty:
        pretty.print_projects(projects, total, args.offset, args.limit)
    else:
        env = envelope.ok(
            projects,
            total=total,
            offset=args.offset,
            limit=args.limit,
            latency_ms=latency_ms,
        )
        print(envelope.to_json(env))


def _cmd_next(args: argparse.Namespace) -> None:
    start = time.monotonic()
    projects, _ = discover.discover(limit=9999)
    scored = schedule.score_projects(projects)[: args.limit]
    latency_ms = int((time.monotonic() - start) * 1000)

    if args.pretty:
        pretty.print_next(scored)
    else:
        env = envelope.ok(scored, limit=args.limit, latency_ms=latency_ms)
        print(envelope.to_json(env))


def _cmd_show(args: argparse.Namespace) -> None:
    if not args.project:
        _missing_arg("show")

    start = time.monotonic()
    status_data = resolve_project_detail(args.project, args.sessions)
    if status_data is None:
        env = envelope.err(f"No project matching {args.project!r}")
        print(envelope.to_json(env))
        sys.exit(1)

    latency_ms = int((time.monotonic() - start) * 1000)

    if args.pretty:
        pretty.print_status(status_data)
    else:
        env = envelope.ok(status_data, latency_ms=latency_ms)
        print(envelope.to_json(env))


def _cmd_chats(args: argparse.Namespace) -> None:
    start = time.monotonic()
    project = _resolve_project_arg(args.project, here=args.here, source="chats")
    status_data = project_session_data(project, args.limit)
    sessions = status_data["sessions"]
    latency_ms = int((time.monotonic() - start) * 1000)

    if args.pretty:
        pretty.print_sessions(status_data)
    else:
        env = envelope.ok(
            sessions,
            project={
                "id": project.get("id"),
                "name": project.get("name"),
                "path": project.get("path"),
            },
            total=len(sessions),
            limit=args.limit,
            latency_ms=latency_ms,
        )
        print(envelope.to_json(env))


def _cmd_resume(args: argparse.Namespace) -> None:
    if not args.project:
        _missing_arg("resume")

    project = discover.resolve_project(args.project)
    if project is None:
        env = envelope.err(f"No project matching {args.project!r}")
        print(envelope.to_json(env))
        sys.exit(1)

    sessions = get_store().project_sessions(project["path"], limit=1)
    if not sessions:
        env = envelope.err(f"No sessions found for {project['name']}")
        print(envelope.to_json(env))
        sys.exit(1)

    latest = sessions[0]
    cmd = resume.full_resume_command(
        project["path"], latest["agent"], latest["session_id"],
        node=latest.get("node"),
    )
    print(cmd)


@contextlib.contextmanager
def _observed_source():
    """Yield a dict that ends up as {"source": ...} plus "warning" on a fallback.

    "index" means the session index answered; "fs" means session files were
    read, either by choice (PJ_BACKEND=fs) or because the index could not
    answer (pj-85c), which also sets "warning"."""
    store = get_store()
    observe = getattr(store, "observe_fallbacks", None)
    out: dict = {}
    if observe is None:
        out["source"] = "cass" if getattr(store, "__name__", "").endswith("cass_facade") else "fs"
        yield out
        return
    with observe() as seen:
        yield out
    out["source"] = "fs" if seen else "index"
    if seen:
        out["warning"] = (f"session index unavailable ({seen[0]}); "
                          "reading session files")


def _cmd_search(args: argparse.Namespace) -> None:
    if not args.query:
        _missing_arg("search")

    if args.compact and args.pretty:
        env = envelope.err("Use either --compact or --pretty, not both", source="search")
        print(envelope.to_json(env))
        sys.exit(1)
    if args.max_chars is not None and args.max_chars <= 0:
        env = envelope.err("--max-chars must be > 0", source="search")
        print(envelope.to_json(env))
        sys.exit(1)

    if remote.is_remote():
        if args.here:
            env = envelope.err("--here is not supported with PJ_REMOTE_URL; pass --project", source="search")
            print(envelope.to_json(env))
            sys.exit(1)
        if args.regex:
            env = envelope.err("--regex is not supported with PJ_REMOTE_URL", source="search")
            print(envelope.to_json(env))
            sys.exit(1)
        start = time.monotonic()
        try:
            resp = remote.search(
                args.query,
                limit=args.limit,
                sort=args.sort,
                project=args.project,
                match=args.match,
                compact=args.compact,
                max_chars=args.max_chars,
            )
        except (ValueError, RuntimeError) as exc:
            env = envelope.err(str(exc), source="remote")
            print(envelope.to_json(env))
            sys.exit(1)
        results = resp.get("results", [])
        latency_ms = int((time.monotonic() - start) * 1000)
        if args.compact:
            text = resp.get("compact")
            if text is None:
                text = compact.format_search(results, args.query, max_chars=args.max_chars)
            print(text)
        elif args.pretty:
            if args.max_chars is not None:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    pretty.print_search(results, args.query, regex=False)
                print(compact.truncate_text(buf.getvalue().rstrip("\n"), args.max_chars))
            else:
                pretty.print_search(results, args.query, regex=False)
        else:
            env = envelope.ok(
                results,
                query=args.query,
                project=args.project,
                match=args.match,
                sort=args.sort,
                total=len(results),
                latency_ms=latency_ms,
                source="remote",
            )
            if args.max_chars is not None:
                print(compact.trim_json_envelope(env, args.max_chars))
            else:
                print(envelope.to_json(env))
        return

    start = time.monotonic()
    project_filter = args.project
    if args.here:
        if args.project:
            env = envelope.err("Use either --project or --here, not both", source="search")
            print(envelope.to_json(env))
            sys.exit(1)
        current_project = discover.resolve_project_for_cwd()
        if current_project is None:
            env = envelope.err("Current directory is not inside a discovered project", source="search")
            print(envelope.to_json(env))
            sys.exit(1)
        project_filter = current_project["path"]

    try:
        with _observed_source() as source:
            results = search_mod.search(
                args.query,
                limit=args.limit,
                sort=args.sort,
                project=project_filter,
                match=args.match,
                regex=args.regex,
            )
    except ValueError as exc:
        env = envelope.err(str(exc), source="search")
        print(envelope.to_json(env))
        sys.exit(1)
    latency_ms = int((time.monotonic() - start) * 1000)

    hint = None
    if not results and not args.regex and search_mod.looks_like_regex(args.query):
        hint = search_mod.regex_hint(args.query)

    if args.compact:
        print(compact.format_search(results, args.query, regex=args.regex, max_chars=args.max_chars))
    elif args.pretty:
        if args.max_chars is not None:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                pretty.print_search(results, args.query, regex=args.regex)
            print(compact.truncate_text(buf.getvalue().rstrip("\n"), args.max_chars))
        else:
            pretty.print_search(results, args.query, regex=args.regex)
    else:
        from . import fs_store
        nodes = fs_store.mirror_freshness()
        env = envelope.ok(
            results,
            query=args.query,
            project=project_filter,
            here=args.here,
            match=args.match,
            regex=args.regex,
            sort=args.sort,
            total=len(results),
            latency_ms=latency_ms,
            **source,
            **({"nodes": nodes} if nodes else {}),
            **({"hint": hint} if hint else {}),
        )
        if args.max_chars is not None:
            print(compact.trim_json_envelope(env, args.max_chars))
        else:
            print(envelope.to_json(env))


def _slice_around(messages: list[dict], target_idx: int, window: int) -> list[dict]:
    """Return up to `window` messages before and after the message closest to `target_idx`."""
    if not messages:
        return []
    pos = min(
        range(len(messages)),
        key=lambda i: (abs(messages[i].get("idx", i) - target_idx), i),
    )
    start = max(0, pos - window)
    end = min(len(messages), pos + window + 1)
    return messages[start:end]


def _cmd_chat(args: argparse.Namespace) -> None:
    if not args.session_id:
        _missing_arg("chat")

    if args.compact and args.pretty:
        env = envelope.err("Use either --compact or --pretty, not both", source="chat")
        print(envelope.to_json(env))
        sys.exit(1)
    if args.max_chars is not None and args.max_chars <= 0:
        env = envelope.err("--max-chars must be > 0", source="chat")
        print(envelope.to_json(env))
        sys.exit(1)
    if args.around is not None and args.last is not None:
        env = envelope.err("Use either --around or --last, not both", source="chat")
        print(envelope.to_json(env))
        sys.exit(1)
    if args.around is not None and args.around < 0:
        env = envelope.err("--around must be >= 0", source="chat")
        print(envelope.to_json(env))
        sys.exit(1)
    if args.window < 0:
        env = envelope.err("--window must be >= 0", source="chat")
        print(envelope.to_json(env))
        sys.exit(1)

    start = time.monotonic()
    if args.roles:
        roles: set[str] | None = set(args.roles.split(","))
    elif args.compact:
        roles = {"user", "assistant"}
    else:
        roles = None
    include_tools = not (args.no_tools or args.compact)

    if remote.is_remote():
        try:
            resp = remote.chat(
                args.session_id,
                last=args.last,
                around=args.around,
                window=args.window,
                no_tools=not include_tools,
                roles=roles,
                compact=args.compact,
                max_chars=args.max_chars,
            )
        except (ValueError, RuntimeError) as exc:
            env = envelope.err(str(exc), source="remote")
            print(envelope.to_json(env))
            sys.exit(1)
        result = resp.get("session") or {}
        total = resp.get("total_messages", len(result.get("messages", [])))
        latency_ms = int((time.monotonic() - start) * 1000)
        if args.compact:
            text = resp.get("compact")
            if text is None:
                text = compact.format_chat(result, total_messages=total, max_chars=args.max_chars)
            print(text)
        elif args.pretty:
            if args.max_chars is not None:
                buf = io.StringIO()
                with contextlib.redirect_stdout(buf):
                    pretty.print_chat(result)
                print(compact.truncate_text(buf.getvalue().rstrip("\n"), args.max_chars))
            else:
                pretty.print_chat(result)
        else:
            meta_extra = {}
            if args.around is not None:
                meta_extra["around"] = args.around
                meta_extra["window"] = args.window
            env = envelope.ok(
                result,
                total_messages=total,
                latency_ms=latency_ms,
                source="remote",
                **meta_extra,
            )
            if args.max_chars is not None:
                print(compact.trim_json_envelope(env, args.max_chars))
            else:
                print(envelope.to_json(env))
        return

    result = get_store().get_session(
        args.session_id,
        all_branches=args.all_branches,
        include_tools=include_tools,
        roles=roles,
    )

    if result is None:
        env = envelope.err(f"Session {args.session_id!r} not found")
        print(envelope.to_json(env))
        sys.exit(1)

    messages = result["messages"]
    session_total = len(messages)

    if args.around is not None:
        messages = _slice_around(messages, args.around, args.window)
        total = session_total
    else:
        # --last takes from the end before offset/limit
        if args.last is not None:
            messages = messages[-args.last:]
        total = len(messages)

    messages = messages[args.offset:]
    if args.limit is not None:
        messages = messages[: args.limit]

    result["messages"] = messages
    latency_ms = int((time.monotonic() - start) * 1000)

    if args.compact:
        print(compact.format_chat(result, total_messages=total, max_chars=args.max_chars))
    elif args.pretty:
        if args.max_chars is not None:
            buf = io.StringIO()
            with contextlib.redirect_stdout(buf):
                pretty.print_chat(result)
            print(compact.truncate_text(buf.getvalue().rstrip("\n"), args.max_chars))
        else:
            pretty.print_chat(result)
    else:
        meta_extra = {}
        if args.around is not None:
            meta_extra["around"] = args.around
            meta_extra["window"] = args.window
        env = envelope.ok(
            result,
            total_messages=total,
            offset=args.offset,
            limit=args.limit,
            latency_ms=latency_ms,
            **meta_extra,
        )
        if args.max_chars is not None:
            print(compact.trim_json_envelope(env, args.max_chars))
        else:
            print(envelope.to_json(env))


def _cmd_census(args: argparse.Namespace) -> None:
    if args.census_action == "serve":
        from . import census_process, census_server

        port = args.port
        if port is None:
            port = census_process.find_free_port(args.host, census_process.DEFAULT_PORT)
            if port is None:
                last = census_process.DEFAULT_PORT + census_process.PORT_SCAN_ATTEMPTS - 1
                env = envelope.err(
                    f"no free port between {census_process.DEFAULT_PORT} and {last} "
                    f"on {args.host}",
                    source="census",
                )
                print(envelope.to_json(env))
                sys.exit(1)

        census_server.serve(
            host=args.host,
            port=port,
            limit=args.limit,
            check_interval=args.check_interval,
        )
        return

    if args.census_action in ("start", "status", "stop"):
        from . import census_process

        if args.census_action == "start":
            result = census_process.start(
                host=args.host,
                port=args.port,
                limit=args.limit,
                check_interval=args.check_interval,
            )
            if not result.get("running"):
                detail = result.get("error")
                if result.get("status") == "port-unavailable":
                    message = f"census server not started: {detail}"
                elif detail:
                    message = f"census server did not become healthy: {detail}"
                else:
                    message = "census server did not become healthy"
                print(
                    envelope.to_json(
                        {
                            "success": False,
                            "data": result,
                            "meta": {"error": message},
                        }
                    )
                )
                sys.exit(1)
        elif args.census_action == "stop":
            result = census_process.stop()
            if result.get("running") and not result.get("stopped"):
                print(
                    envelope.to_json(
                        {
                            "success": False,
                            "data": result,
                            "meta": {"error": "census server did not stop"},
                        }
                    )
                )
                sys.exit(1)
        else:
            result = census_process.status()

        print(envelope.to_json(envelope.ok(result)))
        return

    from . import census

    snap = census.snapshot(limit=args.limit, include_ports=args.include_ports)
    print(envelope.to_json(envelope.ok(snap["rows"], **snap["meta"])))


def _cmd_ports(args: argparse.Namespace) -> None:
    env = runtime_ports.ports(args.project)
    if args.pretty and env.get("success"):
        pretty.print_ports(env.get("data", []), env.get("meta", {}))
    else:
        print(envelope.to_json(env))
    if not env.get("success"):
        sys.exit(1)


def _cmd_index(args: argparse.Namespace) -> None:
    from . import fs_index

    try:
        if args.index_action == "refresh":
            env = envelope.ok(fs_index.refresh(verify=args.verify), source="index")
        else:
            env = envelope.ok(fs_index.status(), source="index")
    except RuntimeError as exc:  # e.g. SQLite without FTS5
        env = envelope.err(str(exc), source="index")
    if args.pretty and env.get("success"):
        pretty.print_index(env["data"])
    else:
        print(envelope.to_json(env))
    if not env.get("success"):
        sys.exit(1)


def _cmd_annotate(action) -> None:
    start = time.monotonic()
    event = action()
    latency_ms = int((time.monotonic() - start) * 1000)
    env = envelope.ok(event, latency_ms=latency_ms)
    print(envelope.to_json(env))


def main(argv: list[str] | None = None) -> None:
    parser = build_parser()
    # "status" is a hidden alias for "show"
    raw = argv if argv is not None else sys.argv[1:]
    if raw and raw[0] == "status":
        raw = ["show"] + raw[1:]
    if len(raw) >= 2 and raw[0] == "chat" and raw[1] == "list":
        raw = ["chats"] + raw[2:]
    args = parser.parse_args(raw)

    if not args.command:
        parser.print_help()
        sys.exit(1)

    if args.command == "list":
        _cmd_list(args)
    elif args.command == "note":
        if not args.project or not args.text:
            _missing_arg("note")
        _cmd_annotate(lambda: annotate.note(args.project, args.text))
    elif args.command == "prioritize":
        if not args.project or not args.level:
            _missing_arg("prioritize")
        _cmd_annotate(lambda: annotate.prioritize(args.project, args.level))
    elif args.command == "archive":
        if not args.project:
            _missing_arg("archive")
        _cmd_annotate(lambda: annotate.archive(args.project))
    elif args.command == "tag":
        if not args.project or not args.tag_name:
            _missing_arg("tag")
        _cmd_annotate(lambda: annotate.tag(args.project, args.tag_name))
    elif args.command == "next":
        _cmd_next(args)
    elif args.command == "show":
        _cmd_show(args)
    elif args.command == "resume":
        _cmd_resume(args)
    elif args.command == "search":
        _cmd_search(args)
    elif args.command == "chat":
        _cmd_chat(args)
    elif args.command == "chats":
        _cmd_chats(args)
    elif args.command == "ports":
        _cmd_ports(args)
    elif args.command == "index":
        _cmd_index(args)
    elif args.command == "census":
        _cmd_census(args)
