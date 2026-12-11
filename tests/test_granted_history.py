import json

import pytest

from pj import granted_history as gh


def test_policy_reloaded_and_bad_selection_never_widens_access(tmp_path):
    path = tmp_path / "policy"
    grant = {
        "session_id": "s",
        "agent": "codex",
        "project": "demo",
        "source_path": "/data/s.jsonl",
        "messages": [],
    }
    records = [grant]

    def write():
        path.write_text(json.dumps({"tokens": {gh.digest("token"): records}}))

    write()
    assert set(gh._grants(path, "Bearer token")) == {"s"}
    assert gh._grants(path, "Bearer unknown") is None
    grant["messages"] = "*"
    write()
    with pytest.raises(ValueError):
        gh._grants(path, "Bearer token")
    records.clear()
    write()
    assert gh._grants(path, "Bearer token") == {}


def test_search_counts_and_pages_use_projected_sessions():
    def sess(project, title, text):
        return {
            "workspace": project,
            "session_id": project,
            "agent": "codex",
            "title": title,
            "started_at": None,
            "messages": [{"idx": 0, "content": text, "role": "user"}],
        }

    visible = [sess("a", "match match", "plain"), sess("b", "match", "plain")]
    params = {
        "terms": ["match"],
        "match": "any",
        "sort": "relevance",
        "offset": 1,
        "limit": 1,
    }
    result = gh._search(visible, params)
    assert result["total"] == 2
    assert [r["path"] for r in result["results"]] == ["b"]
    assert gh._search(visible, {**params, "terms": ["private"]})["total"] == 0


def test_warm_up_deduplicates_exact_grants_and_continues_on_error(tmp_path, monkeypatch):
    def record(sid):
        return dict(session_id=sid, source_path="/data/" + sid, agent="codex",
                    project="demo", messages="all")

    policy = tmp_path / "policy"
    first, second = record("a"), record("b")
    policy.write_text(json.dumps({"tokens": {"a": [first, second], "b": [second]}}))
    classified = []

    def visible(grant):
        if grant == first:
            raise OSError()
        return grant

    monkeypatch.setattr(gh, "_visible", visible)
    monkeypatch.setattr(gh, "_classified", lambda sessions, *_: classified.extend(sessions))
    assert gh.warm_grants(policy, lambda: "model", None) == 1
    assert classified == [second]
