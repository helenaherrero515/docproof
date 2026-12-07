"""FR-6's acceptance number: how often the top 3 chunks hold the fix evidence.

FR-6 (docs/PRD.md) asks that the top 3 chunks hold the fix evidence for 70% or more of
backtest bugs. The bugs are the scorable branch-drift pairs (`eval.backtest`: a command
broken on the v1 tree whose maintainer's fix passes under the same CLI). For each one the
broken side becomes a record as the ablation makes it (`backtest.to_record`: target, V1
error, argv), and its evidence is built as `docproof fix` builds it: the service-model
index of the target (`retrieve.index.for_models`) and `retrieve.rerank.evidence`, which
fuses dense and sparse candidates and keeps the reranker's best 3 at or above its floor.

The headline is strict. A pair's fix evidence is in the top 3 when the chunks include the
chunk of the operation the maintainer's fixed command calls (`<service>.<operation>` as the
index names it) and their text names every option the fix adds (an option of the fixed
command that the broken one lacks, such as `--share-name` for `--name`). Most fixes keep
the operation the broken command already names, so the operation alone is found almost
always; the options are what the agent needs. `operation_rate` is the looser reading,
the operation's chunk alone. Every scorable pair counts in both. A miss is one of:

- "no_chunks": the broken command names no service the index holds (a custom command such
  as `s3 cp`, or an unknown service), so nothing was looked up;
- "answer_not_indexed": the fixed command calls no operation among the chunks of the broken
  command's service (a custom command, or an operation of another service);
- "below_floor": no chunk reached the reranker's floor, even after the wider query;
- "not_in_top_3": chunks came back, but not the fixed command's;
- "options_missing": the operation's chunk is there, but an option the fix adds is not
  named in the top chunks.

`indexed` repeats the rate over the pairs whose fixed operation has a chunk, which is what
the reranker could have found.

SIE is what is measured. With no key, or when SIE fails during the run (`rerank` then
answers from the service models alone, `stats.source` "models"), this stops with a non-zero
exit and writes nothing: the fallback is not what FR-6 measures.

Pairs are grouped by target and by the service of the broken command, and each group runs
in a thread with its own index. Each index holds one target's service models and keeps
its vectors in the same cache directory as `docproof fix`; a query only ever looks at one
service's chunks, so a group's answers are those of one shared index. Separate indexes keep
the call counts and the source of each answer apart between threads.

The SIE key is read from the environment (`.env` through `cli.load_env`) and never printed.
"""

import argparse
import json
import os
import random
import re
import sys
from collections import Counter
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from docproof.eval import backtest, metrics
from docproof.extract import shell
from docproof.retrieve import index as retrieval
from docproof.retrieve import rerank
from docproof.retrieve.index import HybridIndex
from docproof.retrieve.sources import aws

TARGET = 0.70  # FR-6's acceptance rate
OUT = Path("eval/retrieval.json")
MISSES = ("no_chunks", "answer_not_indexed", "below_floor", "not_in_top_3", "options_missing")
# Index statistics added up into the run's SIE call count.
_COUNTED = ("encode", "sparse", "rerank", "chunks", "widened")


class Unavailable(RuntimeError):
    """SIE could not answer, so the evidence came from the service models alone."""


def scorable(pairs: list[dict]) -> list[dict]:
    """The pairs the backtest scores: those whose answer passes under the broken side's CLI."""
    return [pair for pair in pairs if pair.get("answer_portable")]


def expected(models: aws.ServiceModels, pair: dict) -> str | None:
    """The chunk id of the operation the maintainer's fixed command calls, or None when it
    calls no operation of the service models (a custom command, an unknown name)."""
    argv = shell.parse(pair["answer"]["code"]).argv or ()
    found = aws.inspect_command(models, argv)
    if found["status"] != "ok":
        return None
    operation = models.operation(found["service"], found["operation"])
    return f"{operation.service}.{operation.name}" if operation is not None else None


def added_options(pair: dict) -> list[str]:
    """The options the maintainer's fixed command passes and the broken one does not."""
    return sorted(set(_options(pair["answer"]["code"])) - set(_options(pair["broken"]["code"])))


def _options(code: str) -> list[str]:
    argv = shell.parse(code).argv or ()
    return [word.split("=", 1)[0] for word in argv if word.startswith("--") and len(word) > 2]


def _named(option: str, texts: list[str]) -> bool:
    pattern = re.compile(rf"(?<![\w-]){re.escape(option)}(?![\w-])")
    return any(pattern.search(text) for text in texts)


def service_of(models: aws.ServiceModels, pair: dict) -> str | None:
    """The service the broken command names, as `rerank.evidence` reads it."""
    argv = shell.parse(pair["broken"]["code"]).argv or ()
    return aws.inspect_command(models, argv)["service"]


def score_pair(pair: dict, index: HybridIndex, sie: Any, models: aws.ServiceModels) -> dict:
    """One pair's row: the chunk ids of its evidence, whether the fixed operation's is
    among them, why not, and the SIE calls it took. Raises `Unavailable` when the evidence
    came from the fallback."""
    record = backtest.to_record(pair)
    argv = shell.parse(record["code"]).argv or ()
    error = (record.get("run") or {}).get("error")
    before = index.stats.calls
    texts = rerank.evidence(index, sie, models, argv, error)
    source = index.stats.source
    if source == "models":
        raise Unavailable(index.stats.reason or "SIE could not be used")
    service = aws.inspect_command(models, argv)["service"]
    chunks = index.chunks(service)
    ids_by_text = {chunk.text: chunk.id for chunk in chunks}
    top = [ids_by_text.get(text, "?") for text in texts]
    want = expected(models, pair)
    indexed = want is not None and want in {chunk.id for chunk in chunks}
    operation_hit = indexed and want in top
    added = added_options(pair)
    missing = [option for option in added if not _named(option, texts)]
    hit = operation_hit and not missing
    why = None
    if not hit:
        if source == "none":
            why = "no_chunks"
        elif not indexed:
            why = "answer_not_indexed"
        elif not top:
            why = "below_floor"
        elif not operation_hit:
            why = "not_in_top_3"
        else:
            why = "options_missing"
    return {
        "id": pair["id"],
        "target": record["target"],
        "expected": want,
        "indexed": indexed,
        "top": top,
        "added_options": added,
        "options_missing": missing,
        "operation_hit": operation_hit,
        "hit": hit,
        "miss": why,
        "source": source,
        "calls": index.stats.calls - before,
    }


def measure(
    pairs: list[dict],
    sie: Any,
    models: Callable[[str], aws.ServiceModels],
    index: Callable[[str], HybridIndex],
    *,
    workers: int = 4,
) -> dict:
    """Score `pairs` (already scorable) and sum them up.

    `models(target)` gives a target's service models and `index(target)` a new index over
    them; one index is made per group of pairs that share a target and a service."""
    groups: dict[tuple[str, str | None], list[int]] = {}
    for number, pair in enumerate(pairs):
        target = pair["broken"]["target"]
        groups.setdefault((target, service_of(models(target), pair)), []).append(number)

    def run(key: tuple[str, str | None]) -> tuple[list[tuple[int, dict]], dict]:
        target = key[0]
        own = index(target)
        rows = [(n, score_pair(pairs[n], own, sie, models(target))) for n in groups[key]]
        return rows, {name: getattr(own.stats, name) for name in _COUNTED}

    rows: list[dict | None] = [None] * len(pairs)
    counted: Counter = Counter()
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool:
        futures = [pool.submit(run, key) for key in groups]
        try:
            for future in futures:
                found, stats = future.result()
                counted.update(stats)
                for number, row in found:
                    rows[number] = row
        except BaseException:
            for future in futures:
                future.cancel()
            raise
    return summarize([row for row in rows if row is not None], counted)


def summarize(rows: list[dict], counted: Counter | None = None) -> dict:
    """The hit rate over every row, the rate over the indexed rows, the misses by reason
    and the SIE calls."""
    counted = counted or Counter()
    hits = sum(row["hit"] for row in rows)
    indexed = [row for row in rows if row["indexed"]]
    misses = {why: [row["id"] for row in rows if row["miss"] == why] for why in MISSES}
    hit_rate = metrics.rate(hits, len(rows))
    return {
        "metric": "FR-6: the top 3 chunks hold the fix evidence",
        "top": rerank.TOP,
        "floor": rerank.FLOOR,
        "target": TARGET,
        "hit_rate": hit_rate,
        "met": hit_rate["rate"] is not None and hit_rate["rate"] >= TARGET,
        "operation_rate": metrics.rate(sum(row["operation_hit"] for row in rows), len(rows)),
        "with_added_options": metrics.rate(
            sum(row["hit"] for row in rows if row["added_options"]),
            sum(1 for row in rows if row["added_options"]),
        ),
        "indexed": metrics.rate(sum(row["hit"] for row in indexed), len(indexed)),
        "misses": {why: ids for why, ids in misses.items() if ids},
        "sie": {
            "calls": counted["encode"] + counted["sparse"] + counted["rerank"],
            "encode": counted["encode"],
            "sparse": counted["sparse"],
            "rerank": counted["rerank"],
            "chunks_embedded": counted["chunks"],
            "widened": counted["widened"],
        },
        "rows": rows,
    }


def _percent(value: float | None) -> str:
    return "n/a" if value is None else f"{100 * value:.1f}%"


def report(result: dict) -> str:
    """The run as a few lines for the terminal."""
    rate, sie = result["hit_rate"], result["sie"]
    verdict = "met" if result["met"] else "MISSED"
    lines = [
        f"FR-6 retrieval: {rate['k']} of {rate['n']} scorable pairs have the fixed operation "
        f"and every option the fix adds in the top {result['top']}: "
        f"{_percent(rate['rate'])} (95% CI {_percent(rate['low'])} to "
        f"{_percent(rate['high'])}); target {_percent(result['target'])}: {verdict}",
    ]
    operation, added = result["operation_rate"], result["with_added_options"]
    lines.append(
        f"  the fixed operation alone: {operation['k']} of {operation['n']}, "
        f"{_percent(operation['rate'])}; pairs whose fix adds an option: {added['k']} of "
        f"{added['n']}, {_percent(added['rate'])}"
    )
    indexed = result["indexed"]
    lines.append(
        f"  over pairs whose fixed operation is indexed: {indexed['k']} of {indexed['n']}, "
        f"{_percent(indexed['rate'])} ({_percent(indexed['low'])} to "
        f"{_percent(indexed['high'])})"
    )
    for why, ids in result["misses"].items():
        lines.append(f"  {why} ({len(ids)}): {', '.join(ids)}")
    lines.append(
        f"SIE calls: {sie['calls']} (encode {sie['encode']}, sparse {sie['sparse']}, "
        f"rerank {sie['rerank']}); {sie['chunks_embedded']} chunk texts embedded, "
        f"{sie['widened']} queries widened"
    )
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    from docproof.cli import load_env

    parser = argparse.ArgumentParser(
        prog="python -m docproof.eval.retrieval",
        description="Measure FR-6: how often the reranked top 3 chunks hold the operation "
        "the maintainer's fix calls and name every option it adds, over the scorable "
        "branch-drift pairs.",
    )
    parser.add_argument("--pairs", type=Path, default=backtest.PAIRS_FILE, help="drift pairs")
    parser.add_argument("--limit", type=int, help="score a random sample of this many pairs")
    parser.add_argument("--seed", type=int, default=7, help="seed for --limit (default 7)")
    parser.add_argument("--out", type=Path, default=OUT, help=f"the result (default {OUT})")
    parser.add_argument("--models", type=Path, help="service models (default: the target's)")
    parser.add_argument("--workers", type=int, default=4, help="groups scored at once")
    args = parser.parse_args(argv)

    load_env()
    if not os.environ.get("SIE_API_KEY", "").strip():
        print("retrieval: SIE_API_KEY is not set. FR-6 measures SIE retrieval and reranking; "
              "the service-model fallback is not that, so nothing was measured",
              file=sys.stderr)  # fmt: skip
        return 2
    try:
        pairs = scorable(backtest.read_pairs(args.pairs))
    except (OSError, ValueError) as error:
        print(f"retrieval: cannot read {args.pairs} ({error})", file=sys.stderr)
        return 1
    of = len(pairs)
    sample = None
    if args.limit is not None and args.limit < of:
        chosen = set(random.Random(args.seed).sample(range(of), args.limit))
        pairs = [pair for number, pair in enumerate(pairs) if number in chosen]
        sample = {"seed": args.seed, "size": args.limit, "of": of}
    if not pairs:
        print(f"retrieval: no scorable pairs in {args.pairs}", file=sys.stderr)
        return 1

    loaded: dict[str, aws.ServiceModels] = {}
    for target in sorted({pair["broken"]["target"] for pair in pairs}):
        data_dir = args.models or aws.default_cache(target)
        loaded[target] = aws.ServiceModels(data_dir)
        if not loaded[target].services():
            print(f"retrieval: no service models for {target} in {data_dir}; run "
                  "`docproof scan` once to export them", file=sys.stderr)  # fmt: skip
            return 1

    from docproof.sie import SIE

    sie = SIE()
    try:
        result = measure(
            pairs,
            sie,
            loaded.__getitem__,
            lambda target: retrieval.for_models(sie, loaded[target], target),
            workers=args.workers,
        )
    except Unavailable as error:
        print(f"retrieval: SIE is unavailable ({error}); the evidence would come from the "
              "service-model fallback, which is not what FR-6 measures. Nothing was written",
              file=sys.stderr)  # fmt: skip
        return 2
    result = {"pairs": str(args.pairs), "scorable": of, "sample": sample, **result}
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8", newline="\n")
    print(report(result))
    print(f"wrote {args.out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
