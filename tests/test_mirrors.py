"""Slice 3 (pj-ty4): mirror auto-discovery, per-node freshness, and foreign-node resume."""
from __future__ import annotations

import json
import os
import time

import pytest

from pj import cli, fs_index, fs_store, paths, resume, search, session_store
from pj.parsers import hermes
from tests.test_fs_index import home  # noqa: F401
from tests.test_hermes import _populate_sample_db


def _write_claude(path, session_id, workspace, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    row = {
        "type": "user",
        "sessionId": session_id,
        "cwd": workspace,
        "uuid": f"{session_id}-0",
        "parentUuid": None,
        "timestamp": "2026-12-01T10:00:00Z",
        "message": {"role": "user", "content": text},
    }
    path.write_text(json.dumps(row) + "\n")


@pytest.mark.parametrize("backend", [fs_store, fs_index])
def test_mirrors_auto_discovered_without_pj_sources(home, monkeypatch, capsys, backend):
    hermes._STAT_CACHE.clear()
    # Populate mirrors under PJ_DATA_DIR/mirrors/<node>/<agent>/... without PJ_SOURCES
    node_a_hermes = paths.mirrors_dir() / "node-a" / "hermes"
    _populate_sample_db(node_a_hermes)
    (paths.mirrors_dir() / "node-a" / ".last_sync").write_text("ok\n")

    node_b_claude = paths.mirrors_dir() / "node-b" / "claude" / "projects" / "-home-dev-app" / "nb-c1.jsonl"
    _write_claude(node_b_claude, "nb-c1", "/home/dev/app", "Remote mirror beacon alpha")
    # Set explicit mtime on node-b .last_sync
    nb_marker = paths.mirrors_dir() / "node-b" / ".last_sync"
    nb_marker.write_text("ok\n")
    old_ts = time.time() - 120
    os.utime(nb_marker, (old_ts, old_ts))

    monkeypatch.delenv("PJ_SOURCES", raising=False)
    monkeypatch.setattr(session_store, "_store", backend)
    if backend is fs_index:
        backend.refresh()

    # Both node-a and node-b sessions are discovered and tagged with node
    h_hits = backend.search_content("Shillong routing needle")
    assert len(h_hits) == 1
    assert h_hits[0]["node"] == "node-a"
    assert h_hits[0]["channel"] == "telegram"

    l_hits = backend.search_content("Remote mirror beacon alpha")
    assert len(l_hits) == 1
    assert l_hits[0]["node"] == "node-b"

    # Freshness surfaced in fs_index.status() and pj search meta.nodes
    st = fs_index.status()
    assert "node-a" in st["nodes"]
    assert "node-b" in st["nodes"]
    assert st["nodes"]["node-a"]["last_sync"] is not None
    assert st["nodes"]["node-b"]["age_secs"] >= 100

    cli.main(["search", "Remote mirror beacon"])
    env = json.loads(capsys.readouterr().out)
    assert env["success"] is True
    assert "node-a" in env["meta"]["nodes"]
    assert "node-b" in env["meta"]["nodes"]
    assert env["data"][0]["matching_sessions"][0]["node"] == "node-b"


def test_foreign_node_resume_command(home, monkeypatch, capsys):
    # Direct unit checks on resume.full_resume_command
    local_cmd = resume.full_resume_command("/w/myrepo", "claude_code", "abc123")
    assert local_cmd == "cd /w/myrepo && claude --resume abc123"

    remote_cmd = resume.full_resume_command("/home/dev/app", "claude_code", "nb-c1", node="node-b")
    assert remote_cmd.startswith("ssh -t node-b ")
    assert "cd /home/dev/app && claude --resume nb-c1" in remote_cmd

    dm_cmd = resume.full_resume_command("hermes:telegram", "hermes", "tg-1", node="node-a")
    assert dm_cmd.startswith("ssh -t node-a ")
    assert "cd " not in dm_cmd
    assert "hermes --resume tg-1" in dm_cmd

    # End-to-end pj resume for a mirrored node-b project
    node_b_claude = paths.mirrors_dir() / "node-b" / "claude" / "projects" / "-home-dev-app" / "nb-c1.jsonl"
    _write_claude(node_b_claude, "nb-c1", "/home/dev/app", "Remote resume target")
    monkeypatch.setattr(session_store, "_store", fs_store)

    cli.main(["resume", "/home/dev/app"])
    out = capsys.readouterr().out.strip()
    assert out.startswith("ssh -t node-b ")
    assert "claude --resume nb-c1" in out
