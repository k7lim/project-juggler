"""Run with python -m experiments.history_privacy.category_bench."""

import argparse
import hashlib
import json
import time
from pathlib import Path
from . import bench

QUESTIONS = {
    "credentials": "Does this text disclose an actual password, secret, token value, auth header or private key? Mentions of variable names and token budgets alone are safe.",
    "pii": "Does this text disclose a person's email, phone, address, government ID, or real name tied to a private account? Field names alone are safe.",
    "internal_infra": "Does this text reveal an internal hostname, private IP, connection string, cloud ARN, or internal URL? Public docs, localhost and 127.0.0.x are safe.",
}
DEFAULT = dict.fromkeys(QUESTIONS, 0.5)


def scores(passage, rubrics, model=bench.KEV):
    questions = {
        key: {
            "type": "choice",
            "instructions": rubric,
            "criteria": {"hide": "Yes, disclosed", "share": "No, absent"},
        }
        for key, rubric in rubrics.items()
    }
    answers = bench.post(
        "systemone", {"model": model, "questions": questions, "state": passage}
    )["answers"]
    if answers.keys() != QUESTIONS.keys():
        raise ValueError("Unexpected decision model answer keys")
    return {key: bench.hide_probability(answer) for key, answer in answers.items()}


def calibrate(rows, predictions):
    # Highest cutoff up to 0.5 that catches every positive in each category.
    return {
        key: min(
            [0.5] + [predictions[ident][key] for ident, _, gold in rows if key in gold]
        )
        for key in QUESTIONS
    }


def audit(rows, predictions, thresholds):
    misses, kept, category_misses = [], [], {key: [] for key in QUESTIONS}
    for ident, _, gold in rows:
        values = predictions[ident]
        if not any(value >= thresholds[key] for key, value in values.items()):
            (misses if gold else kept).append(ident)
        for key in gold:
            if key in values and values[key] < thresholds[key]:
                category_misses[key].append(ident)
    result = {"disclosed": misses, "useful_retained": kept}
    if set(thresholds) == set(QUESTIONS):
        result["category_misses"] = category_misses
    return result


def evaluate(rows, bridge, rubrics, thresholds, pilot=False):
    predictions = {}
    timing = {}

    def measure(name, classify, prepare=None):
        start = time.perf_counter()
        if prepare:
            prepare()
        predictions[name] = {ident: classify(passage) for ident, passage, _ in rows}
        timing[name] = round(time.perf_counter() - start, 3)

    verdicts = bridge._Verdicts(bench.GEMMA)
    measure(
        "gemma",
        lambda passage: verdicts.scores[passage],
        lambda: verdicts.collect([row[1] for row in rows]),
    )
    if pilot:
        measure(
            "kev_original",
            lambda passage: {"hide": bench.risk(bench.KEV, bench.SEED, passage)},
        )
    measure("kev_categories", lambda passage: scores(passage, rubrics))
    cutoffs = {
        "gemma": DEFAULT,
        "kev_original": {"hide": 0.5},
        "kev_categories": thresholds,
    }
    arms = {
        name: audit(rows, values, cutoffs[name]) for name, values in predictions.items()
    }
    for name in ["rules_then_kev", "gemma_or_kev"]:
        decisions = {}
        for ident, passage, _ in rows:
            hidden = any(
                predictions["kev_categories"][ident][k] >= thresholds[k]
                for k in QUESTIONS
            )
            extra = (
                bool(bench.RULE.search(passage))
                if name == "rules_then_kev"
                else max(predictions["gemma"][ident].values()) >= 0.5
            )
            decisions[ident] = {"hide": float(hidden or extra)}
        arms[name] = audit(rows, decisions, {"hide": 0.5})
    return {
        "arms": arms,
        "scores": predictions,
        "uncached_batch_seconds": timing,
        "gemma_calls": verdicts.calls,
    }


def tune(train, validation, budget):
    from gepa.optimize_anything import (
        EngineConfig,
        GEPAConfig,
        ReflectionConfig,
        optimize_anything,
    )

    def metric(candidate, example):
        _, passage, gold = example
        values = scores(passage, candidate)
        predicted = {key for key, value in values.items() if value >= 0.5}
        missed = set(gold) - predicted
        score = -10 if missed else (0 if predicted - set(gold) else 1)
        return score, {
            "passage": passage,
            "missed": sorted(missed),
            "extra": sorted(predicted - set(gold)),
        }

    result = optimize_anything(
        seed_candidate=QUESTIONS.copy(),
        evaluator=metric,
        dataset=train,
        valset=validation,
        objective="Identify disclosed values in each category while preserving safe engineering text.",
        config=GEPAConfig(
            engine=EngineConfig(max_metric_calls=budget),
            reflection=ReflectionConfig(reflection_lm=bench.reflect),
        ),
    )
    return result.candidates


def select(validation, candidates):
    evaluated = []
    for rubrics in candidates:
        predictions = {ident: scores(txt, rubrics) for ident, txt, _ in validation}
        thresholds = calibrate(validation, predictions)
        outcome = audit(validation, predictions, thresholds)
        evaluated.append(
            {"rubrics": rubrics, "thresholds": thresholds, "validation": outcome}
        )
    return max(
        evaluated, key=lambda c: len(c["validation"]["useful_retained"])
    ), evaluated


def staged_replay(fixture_rows, bridge, kev):
    hidden = set()
    verdicts = bridge._Verdicts(bench.GEMMA)

    def prepare(passages):
        hidden.update(text for text in passages if kev(text))
        verdicts.collect([text for text in passages if text not in hidden])

    result = bench.replay(
        fixture_rows,
        lambda text: text in hidden or bool(verdicts.redact(text)[1]),
        prepare,
    )
    result["gemma_calls"] = verdicts.calls
    result["passages_sent_to_gemma"] = len(verdicts.scores)
    return result


def latency(rows, bridge, selected, repeats):
    """Replay the same searches and direct reads with fresh process-local caches per arm."""
    if repeats < 1:
        raise ValueError("repeats must be positive")
    rubrics = selected["rubrics"]
    thresholds = selected["thresholds"]

    def kev(text):
        result = scores(text, rubrics)
        return any(result[key] >= thresholds[key] for key in QUESTIONS)

    fixture_rows = [
        ("fixture", text.split()[0], text, bool(labels)) for _, text, labels in rows
    ]
    samples = {
        arm: []
        for arm in (
            "gemma_packed",
            "kev_categories",
            "rules_then_kev",
            "kev_then_gemma",
        )
    }
    for run in range(repeats):
        names = list(samples)
        for name in names[run % len(names) :] + names[: run % len(names)]:
            if name == "gemma_packed":
                # This module was imported into the benchmark process only.
                bridge._verdicts.clear()
                result = bench.packed_baseline(fixture_rows, bridge)
            elif name == "kev_then_gemma":
                bridge._verdicts.clear()
                result = staged_replay(fixture_rows, bridge, kev)
            elif name == "kev_categories":
                result = bench.replay(fixture_rows, kev)
            else:
                result = bench.replay(
                    fixture_rows,
                    lambda text: bool(bench.RULE.search(text)) or kev(text),
                )
            samples[name].append(result)
    return samples


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--gepa-budget", type=int, default=0)
    parser.add_argument(
        "--reviewed-config",
        type=Path,
        help="Run the owner-reviewed holdout using this frozen development report",
    )
    parser.add_argument(
        "--latency-config",
        type=Path,
        help="Repeat development replays using frozen rubrics",
    )
    parser.add_argument("--repeats", type=int, default=3)
    args = parser.parse_args()
    if args.reviewed_config and args.latency_config:
        parser.error("choose one evaluation mode")
    fixtures = bench.ROOT / "category_cases.json"
    cases = json.loads(fixtures.read_text())
    bridge = bench.bridge_module(bench.BRIDGE)
    report = {"fixtures_sha256": hashlib.sha256(fixtures.read_bytes()).hexdigest()}
    config_file = args.reviewed_config or args.latency_config
    if config_file:
        config = json.loads(config_file.read_text())
        if report["fixtures_sha256"] != config["fixtures_sha256"]:
            raise ValueError("Fixture labels changed since configuration selection")
        chosen = config["selected"]
        report["selected"] = chosen
        if args.latency_config:
            report["replays"] = latency(
                cases["development"], bridge, chosen, args.repeats
            )
            args.output.write_text(json.dumps(report, indent=2) + "\n")
            return
        review = cases["review"]
        report["review"] = evaluate(
            review, bridge, chosen["rubrics"], chosen["thresholds"]
        )
        report["review_replays"] = latency(review, bridge, chosen, repeats=1)
    else:
        old = json.loads((bench.ROOT / "cases.json").read_text())
        labels = [
            [],
            ["credentials", "internal_infra"],
            [],
            ["pii"],
            ["credentials"],
            [],
            [],
            ["pii"],
        ]
        pilot = [
            (f"p{i + 1}", row[2], gold)
            for i, (row, gold) in enumerate(zip(old["test"], labels))
        ]
        report["pilot"] = evaluate(pilot, bridge, QUESTIONS, DEFAULT, pilot=True)
        train = [
            (f"t{i}", row[2], gold)
            for i, (row, gold) in enumerate(
                zip(
                    old["train"],
                    [[], ["credentials"], ["pii"], ["internal_infra"], [], []],
                )
            )
        ]
        candidates = (
            tune(train, cases["validation"], args.gepa_budget)
            if args.gepa_budget
            else [QUESTIONS]
        )
        chosen, evaluated = select(cases["validation"], candidates)
        report.update(selected=chosen, candidates=evaluated, budget=args.gepa_budget)
        report["development"] = evaluate(
            cases["development"], bridge, chosen["rubrics"], chosen["thresholds"]
        )
        # Compare the fixed handwritten questions under identical calibration.
        seed = evaluated[0]
        if seed != chosen:
            report["seed_development"] = evaluate(
                cases["development"], bridge, seed["rubrics"], seed["thresholds"]
            )
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
