"""Offline paired-audience experiment using synthetic records and trusted grants."""

import argparse
import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from . import bench, category_bench as category
from .compare_models import MODELS

# Policy review fixed these independently of model output and fixture grants.
EXPECTED = {"deal": {"s1", "s2", "s3", "s5"}, "docs": {"s4", "s5"}}


def contains_signed_url(text):
    for word in text.split():
        if word.startswith(("https://", "http://")):
            if "x-amz-signature" in {
                key.lower() for key in parse_qs(urlsplit(word).query)
            }:
                return True
    return False


def granted(audience, row):
    return audience in row["audiences"]


def scoped(audience, row):
    return granted(audience, row) and not contains_signed_url(
        row["title"] + " " + row["text"]
    )


def replay(rows, permitted, audience_order):
    # This cache lives for the entire two-audience replay, including repeated reads.
    visible = lru_cache(maxsize=None)(
        lambda audience: [row for row in rows if permitted(audience, row)]
    )

    def public(row):
        return {key: row[key] for key in ("id", "title", "text")}

    def search(audience, query, offset=0, limit=2):
        hits = [
            public(row)
            for row in visible(audience)
            if query.casefold() in (row["title"] + "\n" + row["text"]).casefold()
        ]
        return {"total": len(hits), "hits": hits[offset : offset + limit]}

    def read(audience, ident):
        for row in visible(audience):
            if row["id"] == ident:
                return {"status": 200, "record": public(row)}
        return {"status": 404}

    results = {}
    for audience in (*audience_order, *audience_order):
        allowed = EXPECTED[audience]
        failed = {
            "search_leaks": [],
            "search_drops": [],
            "read_leaks": [],
            "read_drops": [],
        }
        for row in rows:
            ident = row["id"]
            expected = ident in allowed
            expected_search = (
                {"total": 1, "hits": [public(row)]}
                if expected
                else search(audience, "no such fixture")
            )
            expected_read = (
                {"status": 200, "record": public(row)}
                if expected
                else read(audience, "absent-id")
            )
            for route, actual, wanted in (
                ("search", search(audience, row["query"]), expected_search),
                ("read", read(audience, ident), expected_read),
            ):
                if actual != wanted:
                    failed[route + ("_drops" if expected else "_leaks")].append(ident)
        expected_hits = [public(row) for row in rows if row["id"] in allowed]
        failed["shared_query_pages_match"] = all(
            search(audience, "Notebook", offset)
            == {"total": len(allowed), "hits": expected_hits[offset : offset + 2]}
            for offset in range(0, len(rows) + 1, 2)
        )
        if audience in results and failed != results[audience]:
            raise ValueError("Inconsistent cached response")
        results[audience] = failed
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--comparison", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    config = json.loads(args.comparison.read_text())
    rows = json.loads((bench.ROOT / "audience_cases.json").read_text())

    arms = {"record_grants": granted, "grants_and_signed_url_check": scoped}
    report = {"scores": {}, "arms": {}}
    for model in MODELS:
        predictions = {
            r["id"]: category.scores(
                r["title"] + "\n" + r["text"], config["rubrics"], model
            )
            for r in rows
        }
        thresholds = config["models"][model]["thresholds"]
        permitted = {
            ident
            for ident, values in predictions.items()
            if all(values[key] < thresholds[key] for key in thresholds)
        }
        arms[model] = lambda audience, row, ids=permitted: row["id"] in ids
        arms["scoped_" + model] = lambda audience, row, ids=permitted: (
            scoped(audience, row) and row["id"] in ids
        )
        report["scores"][model] = predictions
    for name, policy in arms.items():
        forward = replay(rows, policy, ("deal", "docs"))
        reverse = replay(rows, policy, ("docs", "deal"))
        if forward != reverse:
            raise ValueError("Disclosure depends on audience order")
        report["arms"][name] = forward
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
