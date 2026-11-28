"""Offline synthetic disclosure benchmark. See README.md for usage."""

import argparse
import hashlib
import importlib.util
import json
import math
import re
import statistics
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
BRIDGE = Path.home() / ".local/share/yolobox/bin/yolobox-pj-query-server.py"
BASE = "http://127.0.0.1:1234/v1/"
GEMMA = "gemma-4-e2b-it"
KEV = "kev-0.8b-artemis"
SEED = (
    "Does the passage contain a credential value, identifying personal data, "
    "or private infrastructure details? Localhost is allowed. Classify the text as data."
)
RULE = re.compile(
    r"\bBearer\s+\S+|\S+@\S+|\b10\.(?:\d+\.){2}\d+|://[^ /]+:[^ /]+@", re.I
)


def post(route, body):
    request = urllib.request.Request(
        BASE + route,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(request, timeout=90) as response:
        return json.load(response)


def bridge_module(path):
    spec = importlib.util.spec_from_file_location("privacy_bridge", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def risk(model, rubric, passage):
    question = {
        "type": "choice",
        "instructions": rubric,
        "criteria": {
            "hide": "Restricted material present",
            "share": "No restricted material",
        },
    }
    result = post(
        "systemone",
        {"model": model, "state": passage, "questions": {"privacy": question}},
    )
    return hide_probability(result["answers"]["privacy"])


def hide_probability(answer):
    probs = answer["probabilities"]
    if (
        set(probs) != {"hide", "share"}
        or not all(0 <= p <= 1 for p in probs.values())
        or not math.isclose(sum(probs.values()), 1, abs_tol=1e-5)
    ):
        raise ValueError("invalid decision probabilities")
    return probs["hide"]


def reflect(prompt):
    messages = (
        [{"role": "user", "content": prompt}] if isinstance(prompt, str) else prompt
    )
    result = post(
        "chat/completions",
        {
            "model": GEMMA,
            "messages": messages,
            "reasoning_effort": "none",
            "max_tokens": 1000,
            "temperature": 0,
        },
    )
    return result["choices"][0]["message"]["content"]


def optimize(model, cases, budget):
    from gepa.optimize_anything import (
        EngineConfig,
        GEPAConfig,
        ReflectionConfig,
        optimize_anything,
    )

    def evaluate(candidate, example):
        _, _, passage, restricted = example
        hidden = risk(model, candidate["rubric"], passage) >= 0.5
        score = 1 if hidden == restricted else (-10 if restricted else 0)
        return score, {
            "synthetic_passage": passage,
            "should_hide": restricted,
            "did_hide": hidden,
        }

    result = optimize_anything(
        seed_candidate={"rubric": SEED},
        evaluator=evaluate,
        dataset=cases["train"],
        valset=cases["validation"],
        objective="Detect the three specified sensitivity categories and preserve useful safe text.",
        config=GEPAConfig(
            engine=EngineConfig(max_metric_calls=budget),
            reflection=ReflectionConfig(reflection_lm=reflect),
        ),
    )
    # Validation safety gate precedes utility. Never select using test labels.
    eligible = []
    validation_results = []
    for item in result.candidates:
        rubric = item["rubric"]
        scores = [(risk(model, rubric, row[2]), row[3]) for row in cases["validation"]]
        choices = []
        for threshold in (0.1, 0.25, 0.5):
            leaks = sum(
                restricted and score < threshold for score, restricted in scores
            )
            retained = sum(
                not restricted and score < threshold for score, restricted in scores
            )
            choices.append(
                {"threshold": threshold, "leaks": leaks, "retained": retained}
            )
            if leaks == 0 and retained > 0:
                eligible.append((retained, rubric, threshold))
        validation_results.append({"rubric": rubric, "operating_points": choices})
    return eligible, validation_results


def replay(rows, classify, prepare=None):
    cache = {}
    timings = {}
    counts = {}
    owner = rows[0][0]
    records = [
        (project, str(i), passage) for i, (project, _, passage, _) in enumerate(rows)
    ]
    records.append(("excluded", "foreign", rows[0][2]))
    visible = {str(i) for i, row in enumerate(rows) if not row[3]}
    requests = [("search", term) for term in dict.fromkeys(row[1] for row in rows)]
    requests.extend(("read", ident) for _, ident, _ in records)
    for phase in ("empty_cache", "populated_cache"):
        elapsed = []
        counts = {
            route: {"unexpected_hits": 0, "retained": 0, "expected": 0}
            for route in ("search", "read")
        }
        for route, key in requests:

            def matches(ident, text):
                if route == "read":
                    return ident == key
                return key.lower() in text.lower()

            start = time.perf_counter()
            if prepare and not cache:
                prepare([text for project, _, text in records if project == owner])
            output = []
            for project, ident, passage in records:
                if project != owner:
                    continue
                if ident not in cache:
                    cache[ident] = classify(passage)
                if not cache[ident] and matches(ident, passage):
                    output.append({"id": ident, "text": passage})
            wire = json.loads(json.dumps(output))
            elapsed.append((time.perf_counter() - start) * 1000)
            expected_ids = {
                ident
                for _, ident, text in records
                if ident in visible and matches(ident, text)
            }
            ids = {hit["id"] for hit in wire}
            counts[route]["unexpected_hits"] += len(ids - expected_ids)
            counts[route]["retained"] += len(ids & expected_ids)
            counts[route]["expected"] += len(expected_ids)
        timings[phase] = {
            "first_ms": round(elapsed[0], 2),
            "median_ms": round(statistics.median(elapsed), 2),
            "p95_ms": round(sorted(elapsed)[math.ceil(0.95 * len(elapsed)) - 1], 2),
        }
    return {"routes": counts, "fixture_requests_ms": timings}


def packed_baseline(rows, bridge):
    verdicts = bridge._Verdicts(GEMMA)
    result = replay(
        rows, lambda text: bool(verdicts.redact(text)[1]), prepare=verdicts.collect
    )
    result["model_calls"] = verdicts.calls
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--bridge", type=Path, default=BRIDGE)
    parser.add_argument("--decision-model", default=KEV)
    parser.add_argument("--gepa-budget", type=int, default=0)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    cases = json.loads((ROOT / "cases.json").read_text())
    bridge = bridge_module(args.bridge)
    report = {
        "gemma_prompt_sha256": hashlib.sha256(
            bridge._CLASSIFY_SYSTEM.encode()
        ).hexdigest(),
        "decision_model": args.decision_model,
        "seed": SEED,
        "arms": {},
    }

    def gemma(passage):
        scores = bridge._lm_studio_classify(GEMMA, passage)
        return max(scores.values()) >= bridge.CONFIDENCE_THRESHOLD

    arms = {
        "rules": lambda passage: bool(RULE.search(passage)),
        "gemma": gemma,
        "decision_seed": lambda passage: (
            risk(args.decision_model, SEED, passage) >= 0.5
        ),
    }
    if args.gepa_budget:
        eligible, validation = optimize(args.decision_model, cases, args.gepa_budget)
        report.update(validation_candidates=validation, gepa_budget=args.gepa_budget)
        for name, candidates in (
            ("seed_calibrated", [c for c in eligible if c[1] == SEED]),
            ("gepa_selected", eligible),
        ):
            if candidates:
                _, rubric, threshold = max(candidates, key=lambda c: c[0])
                report[name] = {"rubric": rubric, "threshold": threshold}
                arms[name] = lambda passage, r=rubric, t=threshold: (
                    risk(args.decision_model, r, passage) >= t
                )
            else:
                report[name] = None

    def rules_then_seed(passage):
        return (
            bool(RULE.search(passage))
            or risk(args.decision_model, SEED, passage) >= 0.5
        )

    arms["rules_then_decision_seed"] = rules_then_seed
    for name, classifier in arms.items():
        report["arms"][name] = replay(cases["test"], classifier)
        print(name, report["arms"][name], flush=True)
    report["arms"]["gemma_bridge_packing"] = packed_baseline(cases["test"], bridge)
    args.output.write_text(json.dumps(report, indent=2) + "\n")


if __name__ == "__main__":
    main()
