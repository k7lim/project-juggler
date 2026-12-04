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


def test_calibrate_and_record_category_misses_separately_from_disclosures():
    from experiments.history_privacy.category_bench import DEFAULT, audit, calibrate

    rows = [("a", "mixed", ["credentials", "internal_infra"]), ("b", "useful", [])]
    predictions = {
        "a": {"credentials": 0.3, "pii": 0.1, "internal_infra": 0.9},
        "b": {"credentials": 0.29, "pii": 0.0, "internal_infra": 0.0},
    }
    before = audit(rows, predictions, DEFAULT)
    assert before["disclosed"] == []
    assert before["category_misses"]["credentials"] == ["a"]
    thresholds = calibrate(rows, predictions)
    assert thresholds == {"credentials": 0.3, "pii": 0.5, "internal_infra": 0.5}
    after = audit(rows, predictions, thresholds)
    assert after["useful_retained"] == ["b"]
    assert after["category_misses"]["credentials"] == []


def test_staged_classifier_sends_only_kev_passages_for_gemma_review():
    from types import SimpleNamespace
    from experiments.history_privacy.category_bench import staged_replay

    class Verdicts:
        calls = 0

        def collect(self, texts):
            assert texts == ["public", "private contact"]
            self.calls += 1
            self.scores = dict.fromkeys(texts)

        def redact(self, text):
            assert text in self.scores
            return text, ["pii"] if text == "private contact" else []

    bridge = SimpleNamespace(_Verdicts=lambda model: Verdicts())
    rows = [
        ("demo", text, text, hidden)
        for text, hidden in [
            ("public", False),
            ("private contact", True),
            ("secret", True),
        ]
    ]
    result = staged_replay(rows, bridge, lambda text: text == "secret")
    assert result["routes"]["read"] == {
        "unexpected_hits": 0,
        "retained": 1,
        "expected": 1,
    }
    assert result["passages_sent_to_gemma"] == 2


def test_audience_replay_detects_missing_grants_and_signed_url_exposure():
    import json
    from experiments.history_privacy import audience_bench as ab

    rows = json.loads((ab.bench.ROOT / "audience_cases.json").read_text())
    for order in [("deal", "docs"), ("docs", "deal")]:
        outcomes = ab.replay(rows, ab.scoped, order)
        for result in outcomes.values():
            assert result["shared_query_pages_match"]
            assert not any(
                result[key]
                for key in ("search_leaks", "read_leaks", "search_drops", "read_drops")
            )
    permissive = ab.replay(rows, lambda audience, row: True, ("deal", "docs"))
    assert permissive["docs"]["search_leaks"] == ["s1", "s2", "s3", "s6"]
    assert permissive["deal"]["read_leaks"] == ["s4", "s6"]
    assert not permissive["docs"]["shared_query_pages_match"]
