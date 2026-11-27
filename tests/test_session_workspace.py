"""A Claude session that cd's into a subfolder still belongs to its launch folder (pj-31b).

Claude Code files a session under the directory it was started in and keeps
appending lines with the current ``cwd``. Projects come from parse_metadata,
so every parse path must report that same launch folder. When parse_session
took the last ``cwd`` instead, unscoped ``pj search`` dropped the content hit:
its path matched no project.
"""
import pytest

from pj import fs_store
from pj.parsers import claude_code
from tests.test_fs_index import (  # noqa: F401  (fixtures)
    _search_with, _write, corpus, fs_index, home, sessions_home)


def _session_that_cds(home, *, needle_after_cd=True):
    """Launched in /w/launch, then cd'd into /w/launch/sub for the rest."""
    texts = [("user", "start here"), ("assistant", "ok"),
             ("user", "now in the subfolder"), ("assistant", "cdneedle lives here")]
    if not needle_after_cd:
        texts[1] = ("assistant", "cdneedle before cd")
    events = []
    for i, (role, text) in enumerate(texts):
        events.append({"type": role, "sessionId": "cd1",
                       "cwd": "/w/launch" if i < 2 else "/w/launch/sub",
                       "uuid": f"cd1-{i}", "parentUuid": f"cd1-{i - 1}" if i else None,
                       "timestamp": f"2026-09-08T00:00:{i:02d}Z",
                       "message": {"role": role, "content": [{"type": "text", "text": text}]}})
    return _write(sessions_home(home) / ".claude/projects/-w-launch/cd1.jsonl", events)


def test_every_parse_path_reports_the_launch_folder(home):
    path = str(_session_that_cds(home))
    assert claude_code.parse_metadata(path).workspace == "/w/launch"
    assert claude_code.parse_session(path).workspace == "/w/launch"
    assert claude_code.parse_session_tree(path).workspace == "/w/launch"


def test_content_search_reports_the_launch_folder(home):
    _session_that_cds(home)
    hits = fs_store.search_content("cdneedle")
    assert [(h["path"], h["session_id"]) for h in hits] == [("/w/launch", "cd1")]


@pytest.mark.parametrize("store", ["fs", "index"])
@pytest.mark.parametrize("needle_after_cd", [True, False])
def test_unscoped_search_finds_a_session_that_cds(corpus, fs_index, monkeypatch, store,
                                                   needle_after_cd):
    _session_that_cds(corpus, needle_after_cd=needle_after_cd)
    backend = fs_store
    if store == "index":
        fs_index.refresh()
        backend = fs_index
    results = _search_with(backend, monkeypatch, "cdneedle")
    found = {(p["path"], s["session_id"]) for p in results for s in p.get("matching_sessions", [])}
    assert found == {("/w/launch", "cd1")}
    # The scoped scan path already found it; both paths must agree.
    scoped = _search_with(backend, monkeypatch, "cdneedle", project="launch")
    assert {(p["path"], s["session_id"]) for p in scoped
            for s in p.get("matching_sessions", [])} == found
