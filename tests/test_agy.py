"""Antigravity CLI (agy) transcripts participate in both search backends."""
import json
import sqlite3
from dataclasses import replace

import pytest

from pj import cli, fs_index, fs_store, resume, session_store
from pj.parsers import agy
from tests.test_fs_index import home  # noqa: F401

SID = "8f327c5e-02bf-4879-9470-171e8d5e3de1"


def write_session(app_dir, sid=SID, summary=True):
    """Write a transcript shaped like agy 1.5.15 output under app_dir/brain."""
    logs = app_dir / "brain" / sid / ".system_generated" / "logs"
    logs.mkdir(parents=True, exist_ok=True)
    steps = [
        {"step_index": 0, "source": "USER_EXPLICIT", "type": "USER_INPUT", "status": "DONE",
         "created_at": "2026-11-24T07:08:47Z",
         "content": "<USER_REQUEST>\nPrint agy needle\nsecond line\n</USER_REQUEST>\n"
                    "<ADDITIONAL_METADATA>\nmetadata-only-text\n</ADDITIONAL_METADATA>"},
        {"step_index": 1, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
         "created_at": "2026-11-24T07:08:48Z", "model": "gemini-4-neon-high",
         "input_tokens": 100, "cache_read_tokens": 0, "output_tokens": 10,
         "thinking": "private-thought",
         "tool_calls": [{"name": "run_command", "args": {"CommandLine": "ls"}}]},
        {"step_index": 2, "source": "MODEL", "type": "GENERIC", "status": "DONE",
         "created_at": "2026-11-24T07:08:49Z", "content": "tool-output-needle"},
        {"step_index": 3, "source": "SYSTEM", "type": "SYSTEM_MESSAGE", "status": "DONE",
         "created_at": "2026-11-24T07:08:50Z", "content": "system-needle"},
        {"step_index": 4, "source": "MODEL", "type": "PLANNER_RESPONSE", "status": "DONE",
         "created_at": "2026-11-24T07:08:51Z", "model": "gemini-4-neon-high",
         "input_tokens": 20, "cache_read_tokens": 90, "output_tokens": 5,
         "content": "Answer needle café"},
    ]
    path = logs / "transcript_full.jsonl"
    path.write_text("\n".join(json.dumps(s) for s in steps) + '\nnull\n{"partial":')
    (logs / "transcript.jsonl").write_text(path.read_text())
    if summary:
        with sqlite3.connect(app_dir / "conversation_summaries.db") as db:
            db.execute("CREATE TABLE IF NOT EXISTS conversation_summaries ("
                       "conversation_id text PRIMARY KEY, title text, preview text,"
                       " workspace_uris text)")
            db.execute("INSERT OR REPLACE INTO conversation_summaries VALUES (?, ?, ?, ?)",
                       (sid, "Named agy session", "preview",
                        json.dumps(["file:///w/agy%20project"])))
        db.close()
    return path


def test_parse_transcript_and_metadata(tmp_path):
    path = write_session(tmp_path)
    session = agy.parse_session(str(path))
    assert session.session_id == SID
    assert session.agent == "agy"
    assert session.workspace == "/w/agy project"
    assert session.title == "Named agy session"
    assert session.model == "gemini-4-neon-high"
    assert session.ended_at - session.started_at == 4000
    assert [m.role for m in session.messages] == ["user", "assistant", "tool", "system", "assistant"]
    assert session.messages[0].content == "Print agy needle\nsecond line"
    assert session.messages[1].content == "[Tool: run_command]"
    assert session.messages[4].content == "Answer needle café"
    assert session.tokens == {"input_tokens": 210, "cached_input_tokens": 90,
                              "output_tokens": 15, "total_tokens": 225}
    assert session.counts == {"user_messages": 1, "assistant_messages": 2,
                              "tool_calls": 1, "api_calls": 2}
    assert agy.parse_metadata(str(path)) == replace(session, messages=[])


def test_without_summary_db_titles_from_first_prompt(tmp_path):
    path = write_session(tmp_path, summary=False)
    session = agy.parse_session(str(path))
    assert session.title == "Print agy needle"
    assert session.workspace is None


def test_invalid_transcripts(tmp_path):
    path = tmp_path / "brain" / SID / ".system_generated" / "logs" / "transcript_full.jsonl"
    assert agy.parse_session(str(path)) is None
    path.parent.mkdir(parents=True)
    path.write_text("")
    assert agy.parse_session(str(path)).messages == []


def test_lists_full_transcript_else_truncated(tmp_path):
    full = write_session(tmp_path)
    other = write_session(tmp_path, "other-id")
    other.unlink()
    assert agy.list_sessions(str(tmp_path / "brain")) == sorted(
        [str(full), str(other.with_name("transcript.jsonl"))])


@pytest.mark.parametrize("backend", [fs_store, fs_index])
def test_search(home, monkeypatch, capsys, backend):
    write_session(home / ".gemini/antigravity-cli")
    monkeypatch.setattr(session_store, "_store", backend)
    if backend is fs_index:
        backend.refresh()
    for query in ("agy needle", "tool-output-needle", "system-needle", "café"):
        hits = backend.search_content(query)
        assert {h["session_id"] for h in hits} == {SID}
        assert {h["agent"] for h in hits} == {"agy"}
    assert len(backend.search_sessions("Named agy")) == 1
    assert not backend.search_content("private-thought")
    assert not backend.search_content("metadata-only-text")
    assert backend.get_session(SID)["messages"]
    cli.main(["search", "agy needle"])
    assert SID in capsys.readouterr().out


def test_resume_uses_conversation_flag():
    assert resume.resume_command("agy", "abc") == "agy --conversation abc"
