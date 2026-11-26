"""Antigravity desktop conversations: brain documents plus the state-DB summary index."""
import base64
import json
import sqlite3

import pytest

from pj import cli, fs_index, fs_store, resume, session_store
from pj.parsers import antigravity
from tests.test_fs_index import home  # noqa: F401

SID = "e5db7850-6b31-4593-a445-15dd6cc2daf9"
BARE = "0000aaaa-0000-0000-0000-000000000000"


def _varint(n):
    out = bytearray()
    while True:
        byte = n & 0x7F
        n >>= 7
        out.append(byte | (0x80 if n else 0))
        if not n:
            return bytes(out)


def _len(number, payload):
    if isinstance(payload, str):
        payload = payload.encode()
    return _varint(number << 3 | 2) + _varint(len(payload)) + payload


def _int(number, value):
    return _varint(number << 3) + _varint(value)


def _ts(number, seconds):
    return _len(number, _int(1, seconds) + _int(2, 500_000_000))


def _summary(title, workspace, notify):
    call = _len(1, "call-id") + _len(2, "notify_user") + _len(3, json.dumps({"Message": notify}))
    latest = _len(1, _len(5, _len(4, call)))
    return (_len(1, title) + _int(2, 55) + _ts(3, 1767677432) + _ts(7, 1767677116)
            + _len(9, _len(1, workspace) + _len(2, "file:///")) + _len(12, latest))


def write_app(home, with_summary=True):
    app = home / ".gemini/antigravity"
    (app / "conversations").mkdir(parents=True)
    for sid in (SID, BARE):
        (app / "conversations" / f"{sid}.pb").write_bytes(b"\x8f\x12encrypted")
    brain = app / "brain" / SID
    brain.mkdir(parents=True)
    (brain / "task.md").write_text("# Task: Research Cruise Excursions\n- [x] roatan needle")
    (brain / "task.md.metadata.json").write_text(json.dumps({"updatedAt": "2026-01-06T05:27:06Z"}))
    (brain / "report.md").write_text("# Report\ncozumel needle café")
    (brain / "report.md.metadata.json").write_text(json.dumps({"updatedAt": "2026-01-06T05:25:00Z"}))
    (brain / "report.md.resolved.0").write_text("revision-only-needle")
    (app / "brain" / BARE).mkdir()
    db_dir = home / "Library/Application Support/Antigravity/User/globalStorage"
    db_dir.mkdir(parents=True)
    with sqlite3.connect(db_dir / "state.vscdb") as db:
        db.execute("CREATE TABLE ItemTable (key TEXT UNIQUE ON CONFLICT REPLACE, value BLOB)")
        if with_summary:
            entry = _len(1, SID) + _len(2, _len(1, base64.b64encode(_summary(
                "Cruise Excursion Research", "file:///w/cruise%20ports", "Final notify needle"))))
            db.execute("INSERT INTO ItemTable VALUES (?, ?)",
                       (antigravity._SUMMARY_KEY, base64.b64encode(_len(1, entry)).decode()))
    db.close()
    return app


def _path(app, sid=SID):
    return str(app / "conversations" / f"{sid}.pb")


def test_parse_documents_and_summary(home):
    app = write_app(home)
    session = antigravity.parse_session(_path(app))
    assert session.agent == "antigravity"
    assert session.title == "Cruise Excursion Research"
    assert session.workspace == "/w/cruise ports"
    assert session.started_at == 1767677116500
    assert session.counts == {"documents": 2}
    contents = [m.content for m in session.messages]
    assert contents[0].startswith("[report.md]\n# Report")  # oldest updatedAt first
    assert contents[1].startswith("[task.md]\n")
    assert contents[2] == "Final notify needle"
    assert not any("revision-only" in c for c in contents)
    meta = antigravity.parse_metadata(_path(app))
    assert meta.messages == [] and meta.title == session.title


def test_without_summary_titles_from_first_document(home):
    app = write_app(home, with_summary=False)
    session = antigravity.parse_session(_path(app))
    assert session.workspace is None
    assert session.title == "Report"
    bare = antigravity.parse_session(_path(app, BARE))
    assert bare.messages == [] and bare.title is None and bare.started_at


def test_lists_pb_files_and_tolerates_missing(home, tmp_path):
    app = write_app(home)
    (app / "conversations" / ".DS_Store").write_text("x")
    assert antigravity.list_sessions(str(app / "conversations")) == sorted([_path(app, BARE), _path(app)])
    assert antigravity.parse_session(str(tmp_path / "nope.pb")) is None


def test_garbage_summary_is_ignored():
    assert antigravity._decode_summary(_len(1, "T") + _len(12, b"\xff\xff")) ["notify"] is None


@pytest.mark.parametrize("backend", [fs_store, fs_index])
def test_search(home, monkeypatch, capsys, backend):
    write_app(home)
    monkeypatch.setattr(session_store, "_store", backend)
    if backend is fs_index:
        backend.refresh()
    for query in ("roatan needle", "café", "Final notify needle"):
        hits = backend.search_content(query)
        assert {h["session_id"] for h in hits} == {SID}
        assert {h["agent"] for h in hits} == {"antigravity"}
    assert not backend.search_content("revision-only-needle")
    assert len(backend.search_sessions("Cruise Excursion")) == 1
    assert backend.get_session(SID)["messages"]
    cli.main(["search", "roatan needle"])
    assert SID in capsys.readouterr().out


def test_resume_opens_app():
    assert resume.resume_command("antigravity", "abc") == "open -a Antigravity"
