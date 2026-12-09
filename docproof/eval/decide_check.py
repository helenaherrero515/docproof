"""D-70's measurement: can SIE tell a doc bug from a failure that is not one?

The answer key is failures whose answer is known without asking a model:

- the broken v1 side of every branch-drift pair (`backtest.to_record`): doc bugs, because
  the AWS CLI maintainers changed the command and their version passes;
- the pilot's hand triage (`eval/labels/pilot-hand-triage.csv`, D-68) for the commands
  that still fail in a scan of the 800-command sample.

The records are split by id with a seeded shuffle, half of each group (drift, labeled doc
bugs, labeled others) to "calibration" and half to "test". A choice is made on the
calibration half only; both halves are reported.

What is measured, as AUC (the chance that a random doc bug scores above a random failure
that is not one; 0.5 is a coin flip, under 0.5 is backwards):

- SIE Decide's probability of yes for each question in `QUESTIONS`. The first is the one
  triage asked before D-70; the others are rewordings.
- SIE Classify's score for the `doc_bug` label, all six labels offered.

Then the routing triage ships: the rules first, else `triage.classify.classify`, then
`route`. Per half, how many doc bugs and how many other failures go to repair, to a
person, or to the report; and the same counts for the routing before D-70, when Decide's
probability went through the 0.4 and 0.8 thresholds.

SIE answers are kept on disk (`--cache`, default `.docproof/sie-cache`), so a run cut
short by the network resumes where it stopped and a rerun on the same inputs is free.
Writes `eval/decide-check.json`. The SIE key is read from the environment and never printed.
"""

import argparse
import csv
import json
import os
import random
import sys
from collections import Counter
from collections.abc import Callable
from pathlib import Path

from docproof.eval import backtest
from docproof.triage import classify as triage
from docproof.triage import rules

OUT = Path("eval/decide-check.json")
CACHE = Path(".docproof/sie-cache")
LABELS = Path("eval/labels/pilot-hand-triage.csv")

QUESTIONS = {
    "before_d70": "Would this fail for a reader who swapped in real values?",
    "command_wrong": (
        "Is the command itself written wrong, so the tool rejects one of its options, "
        "arguments or its syntax?"
    ),
    "doc_should_change": "Should the documented command be corrected to fix this error?",
    "not_environment": (
        "Is this error caused by a mistake in the documented command, rather than by a "
        "missing local file, a made-up example value or the machine it ran on?"
    ),
    "option_unknown": (
        "Does the error say the tool does not recognize an option, argument or command "
        "exactly as the documentation wrote it?"
    ),
}


def auc(positives: list[float], negatives: list[float]) -> float | None:
    """Share of (positive, negative) pairs the score orders right, ties counting half."""
    if not positives or not negatives:
        return None
    right = sum((p > n) + 0.5 * (p == n) for p in positives for n in negatives)
    return round(right / (len(positives) * len(negatives)), 4)


def split(groups: dict[str, list[str]], seed: int = 7) -> dict[str, str]:
    """Record id -> "calibration" or "test": half of each group, by a seeded shuffle of
    the sorted ids. An odd group gives the extra record to "test"."""
    rng = random.Random(seed)
    side = {}
    for name in sorted(groups):
        ids = sorted(groups[name])
        order = list(range(len(ids)))
        rng.shuffle(order)
        for rank, index in enumerate(order):
            side[ids[index]] = "calibration" if rank < len(ids) // 2 else "test"
    return side


def answer_key(pairs: list[dict], scan: list[dict], labels: dict[str, str]):
    """(records by id, truth by id: True for a doc bug, groups of ids for the split)."""
    records, truth = {}, {}
    groups: dict[str, list[str]] = {"drift": [], "labeled_doc_bug": [], "labeled_other": []}
    for pair in pairs:
        record = backtest.to_record(pair)
        record["id"] = f"drift:{record['id']}"
        records[record["id"]], truth[record["id"]] = record, True
        groups["drift"].append(record["id"])
    for record in scan:
        if record["id"] in labels and (record.get("run") or {}).get("error"):
            bug = labels[record["id"]] == "doc_bug"
            records[record["id"]], truth[record["id"]] = record, bug
            groups["labeled_doc_bug" if bug else "labeled_other"].append(record["id"])
    return records, truth, groups


def measure(records: dict, truth: dict, side: dict, sie, lookup: Callable | None) -> dict:
    """AUC per question and for Classify, per half; then the shipped routing per half."""
    scores: dict[str, dict[str, float]] = {name: {} for name in QUESTIONS}
    classify_score, routes, before = {}, Counter(), Counter()
    for rid, record in sorted(records.items()):
        text = triage.evidence(record)
        for name, question in QUESTIONS.items():
            scores[name][rid] = sie.decide(question, text)
        ranked = dict(sie.classify(text, list(triage.LABELS.values())))
        classify_score[rid] = ranked.get(triage.LABELS["doc_bug"], 0.0)
        bare = {key: value for key, value in record.items() if key != "triage"}
        ruled = rules.classify(bare, lookup)
        decided = ruled or triage.classify(bare, sie)
        kind = "doc_bug" if truth[rid] else "other"
        routes[f"{side[rid]}|{kind}|{triage.route(decided)}"] += 1
        # Before D-70: Decide answered when Classify was under 0.6 or said doc bug, and
        # its probability went through the 0.4 and 0.8 thresholds.
        if not ruled:
            score = decided["classify_score"]
            asked = score < triage.SECOND_OPINION_BELOW or decided["class"] == "doc_bug"
            p = scores["before_d70"][rid] if asked else None
            ruled = {"class": decided["class"], "classify_score": score, "decide_p": p}
        before[f"{side[rid]}|{kind}|{triage.route(ruled)}"] += 1

    def per_half(values: dict[str, float]) -> dict:
        out = {}
        for half in ("calibration", "test"):
            ids = [rid for rid in values if side[rid] == half]
            out[half] = auc([values[r] for r in ids if truth[r]],
                            [values[r] for r in ids if not truth[r]])  # fmt: skip
        return out

    counts = Counter((side[rid], truth[rid]) for rid in records)
    on_bugs = [value for rid, value in scores["before_d70"].items() if truth[rid]]
    return {
        "records": {
            half: {"doc_bugs": counts[(half, True)], "other": counts[(half, False)]}
            for half in ("calibration", "test")
        },
        "decide_auc": {name: per_half(values) for name, values in scores.items()},
        "decide_highest_on_a_doc_bug": round(max(on_bugs), 4) if on_bugs else None,
        "classify_doc_bug_auc": per_half(classify_score),
        "routes": dict(sorted(routes.items())),
        "routes_before_d70": dict(sorted(before.items())),
        "questions": QUESTIONS,
        "split": dict(sorted(side.items())),
    }


def main(argv: list[str] | None = None) -> int:
    from docproof.cli import load_env
    from docproof.retrieve.sources import aws

    parser = argparse.ArgumentParser(
        prog="python -m docproof.eval.decide_check",
        description="Measure how well SIE Decide and Classify tell doc bugs from other "
        "failures, on the branch-drift pairs and the pilot's hand labels (D-70).",
    )
    parser.add_argument("--pairs", type=Path, default=backtest.PAIRS_FILE, help="drift pairs")
    parser.add_argument("--scan", type=Path, required=True, help="a scan of the 800-command sample")
    parser.add_argument("--labels", type=Path, default=LABELS, help="hand labels (D-68)")
    parser.add_argument("--seed", type=int, default=7, help="seed for the split (default 7)")
    parser.add_argument("--models", type=Path, help="service models (default: the target's)")
    parser.add_argument("--out", type=Path, default=OUT, help=f"the result (default {OUT})")
    parser.add_argument("--cache", type=Path, default=CACHE, help=f"SIE answers (default {CACHE})")
    args = parser.parse_args(argv)

    load_env()
    if not os.environ.get("SIE_API_KEY", "").strip():
        print("decide_check: SIE_API_KEY is not set; nothing was measured", file=sys.stderr)
        return 2
    try:
        pairs = backtest.read_pairs(args.pairs)
        with args.scan.open(encoding="utf-8") as handle:
            scan = [json.loads(line) for line in handle if line.strip()]
        with args.labels.open(encoding="utf-8", newline="") as handle:
            labels = {row["id"]: row["class"] for row in csv.DictReader(handle)}
    except (OSError, ValueError, KeyError) as error:
        print(f"decide_check: {error}", file=sys.stderr)
        return 1
    records, truth, groups = answer_key(pairs, scan, labels)
    if not any(truth.values()) or all(truth.values()):
        print("decide_check: the answer key needs doc bugs and other failures", file=sys.stderr)
        return 1
    side = split(groups, args.seed)
    target = next(iter(records.values()))["target"]
    models = aws.ServiceModels(args.models or aws.default_cache(target))
    lookup = (lambda argv: aws.inspect_command(models, argv)) if models.services() else None

    from docproof.sie import SIE, SIEError

    try:
        result = measure(records, truth, side, SIE(cache_dir=args.cache), lookup)
    except SIEError as error:
        print(f"decide_check: {error}; run it again to resume from {args.cache}", file=sys.stderr)
        return 1
    result["inputs"] = {"pairs": str(args.pairs), "scan": str(args.scan),
                        "labels": str(args.labels), "seed": args.seed}  # fmt: skip
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    rows = [(f"Decide, {name}", halves) for name, halves in result["decide_auc"].items()]
    rows.append(("Classify, doc_bug score", result["classify_doc_bug_auc"]))
    for name, halves in rows:
        print(f"{name:<28} AUC calibration {halves['calibration']}, test {halves['test']}")
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
