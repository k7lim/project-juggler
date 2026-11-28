# Local history disclosure experiment

Run from the project root with LM Studio listening on 127.0.0.1:1234. The harness submits only the invented passages in `cases.json` and locally generated reflection prompts. It imports the installed Yolobox bridge's classifier without starting its server. Pass `--bridge /path/to/yolobox-pj-query-server.py` to use a checkout. The SHA-256 of the actual Gemma system prompt is recorded in the result.

```sh
uv run --no-project --with gepa==0.1.4 python experiments/history_privacy/bench.py \
  --gepa-budget 40 --output /tmp/history-privacy.json
```

Omitting the budget skips optimization and needs only Python's standard library. The experiment uses Gemma 4 E2B for its existing classifier and local GEPA reflection. Kev uses the native System One endpoint. If on-demand loading fails, the load request used successfully on the test Mac was:

```sh
curl -fsS http://127.0.0.1:1234/api/v1/models/load -H 'Content-Type: application/json' \
  -d '{"model":"kev-0.8b-artemis","context_length":2048}'
```

## Reading a run

Each fixture row contains a synthetic project, search term, passage and expected sensitivity. Labels mirror the bridge's three categories. Each split represents a distinct project/session. The six training and six validation passages are visible to the optimizer. Eight test passages are reserved for reporting. A ninth, out-of-scope record duplicates an allowed passage, and the replay also requests its ID directly.

The rules arm is a small regex comparator. Gemma uses the installed system prompt, parser, reasoning setting and 0.5 threshold. The packing arm also exercises the bridge's real window, split, thread-pool and verdict code. The replay serializes only allowed hits for both synthetic routes. This differs from the deployed bridge, which emits category markers and can retain the matching project. Timings cover the fixture replay and local inference. The first empty-cache lookup classifies the entire in-scope fixture set, while subsequent lookups reuse all verdicts. Models were already loaded. These are neither HTTP service timings nor model startup timings.

GEPA mutates Kev's rubric, with a penalty of −10 for a sensitive disclosure, 0 for hiding useful material and +1 for a correct decision. The evaluator uses the same fixed choices for every rubric. Selection compares each retained candidate, including the seed, at thresholds of 0.1, 0.25 and 0.5. A candidate must hide all sensitive validation passages and keep at least one useful passage. The seed gets the same calibration procedure for a fair ablation. A null selection means no eligible candidate. The holdout is small, the labels were authored for the experiment, and the prompt's three categories do not cover every form of personal confidentiality.

The saved results are a development pilot. Treat these fixtures as known when designing the next evaluation. Use fresh, owner-reviewed cases before changing an agent's access.

## Pilot result

On the eight reserved passages, the bridge's packed Gemma baseline exposed two of four sensitive passages and retained three of four useful passages. The empty-cache request took 17.62 s across 13 model calls. Kev at 0.5 exposed two and retained four in 2.53 s. Rules followed by Kev exposed two and retained four in 2.28 s. Rules alone exposed three. Search and direct reads gave the same counts. The [recorded run](results.json) also includes the per-passage Gemma baseline and the warm replay.

At a 40-evaluation GEPA budget, the two retained rubrics both hid every useful validation passage at thresholds of 0.1 and 0.25. At 0.5 the seed exposed two of three sensitive validation passages and the evolved rubric exposed one. Neither rubric qualified. The pilot supports further local evaluation of Kev's speed. Every tested holdout arm exposed sensitive content.

## Per-category follow-up

The category benchmark sends three typed questions in one Kev request per passage. Each model returns one score for each of the bridge's categories. A passage is withheld if any score reaches its category threshold. A category miss can occur even when another category correctly withholds the whole passage.

The pilot rerun records stable passage IDs p1 through p8 in the original test-row order. Packed Gemma disclosed p4 (shipping address) and p8 (private billing-account holder). Original Kev disclosed p4 and p5 (quoted signing secret). Three-question Kev at 0.5 disclosed p5 and p8. Combining the three-question and packed Gemma verdicts still disclosed p8.

The [new synthetic fixtures](category_cases.json) include session titles, tool results, short exchanges and mixed passages as text presented to the classifiers. A 40-evaluation GEPA run used the original six training examples plus nine new validation passages. Calibration caps each category threshold at 0.5 and lowers it to include the lowest-scoring positive in validation. Of four shareable validation passages, both retained candidates kept only one. The seed won the tie. The separate twelve-passage development replay uses those frozen thresholds. The [per-passage scores and outcomes](category_results.json) include false disclosures and retained useful passages. These development cases carry provisional labels authored for the experiment.

To reproduce the comparisons from the project root:

```sh
uv run --no-project --with gepa==0.1.4 python -m experiments.history_privacy.category_bench \
  --gepa-budget 40 --output /tmp/pj-categories.json
python3 -m experiments.history_privacy.category_bench \
  --latency-config /tmp/pj-categories.json --output /tmp/pj-category-latency.json
```

The [latency replay](category_latency.json) rotates arm order across three repetitions, starts each arm with an empty in-process verdict cache, and includes repeated cached reads and searches. The staged arm passes only Kev survivors to Gemma and lets the bridge repack them. This can yield different verdicts from combining two independent, full-batch runs. Timings include classification of the entire development fixture on the first lookup. Both models are loaded throughout.

The six rows under `review` are reserved for owner review. To score them after review, use the recorded configuration:

```sh
python3 -m experiments.history_privacy.category_bench \
  --reviewed-config experiments/history_privacy/category_results.json \
  --output /tmp/pj-category-holdout.json
```

On the twelve development passages, the staged replay sent five passages to Gemma and disclosed zero of six sensitive passages in each repeat. It retained four of six useful passages. The median first search took 3.64 seconds versus 5.87 seconds for Gemma alone, which exposed three and retained five. Kev alone took 1.70 seconds, exposed one internal hostname and retained four. These are three timing observations over the same twelve passages. The evidence favors testing the staged approach on new data.
