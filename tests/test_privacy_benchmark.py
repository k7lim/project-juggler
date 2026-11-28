"""Offline tests for the synthetic experiment's disclosure counters."""

from experiments.history_privacy.bench import replay


def test_scope_and_mixed_search_hit_on_both_routes():
    rows = [
        ["demo", "journal", "journal is on disk", False],
        ["demo", "journal", "journal includes a credential", True],
    ]
    calls = []

    def classify(text):
        calls.append(text)
        return "credential" in text

    result = replay(rows, classify)
    assert result["routes"] == {
        "search": {"unexpected_hits": 0, "retained": 1, "expected": 1},
        "read": {"unexpected_hits": 0, "retained": 1, "expected": 1},
    }
    assert calls == [row[2] for row in rows]
    leaky = replay(rows, lambda text: False)
    assert all(route["unexpected_hits"] == 1 for route in leaky["routes"].values())
