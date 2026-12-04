"""Compare local System One models using identical frozen category rubrics."""

import argparse
import json
from pathlib import Path
from time import perf_counter

from . import bench, category_bench as category

MODELS = (bench.KEV, "d3-mini-artemis")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads((bench.ROOT / "category_cases.json").read_text())
    rubrics = json.loads((bench.ROOT / "category_results.json").read_text())[
        "selected"
    ]["rubrics"]
    report = {"rubrics": rubrics, "models": {}}
    for model in MODELS:
        result = {}
        for split in ("validation", "development", "review"):
            start = perf_counter()
            rows = cases[split]
            predictions = {
                ident: category.scores(text, rubrics, model) for ident, text, _ in rows
            }
            seconds = round(perf_counter() - start, 3)
            if split == "validation":
                thresholds = category.calibrate(rows, predictions)
                result["thresholds"] = thresholds
            result[split] = {
                "outcome": category.audit(rows, predictions, thresholds),
                "scores": predictions,
                "batch_seconds": seconds,
            }
        report["models"][model] = result
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
