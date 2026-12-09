"""Metrics with Wilson 95% intervals: triage accuracy, verified fix rate, maintainer
agreement, false fix rate, abstention quality, cost and speed (docs/EVALUATION.md).

Everything here is arithmetic over records, hand labels, the backtest's scored pairs and a
human review file. No model is called and nothing is run. `summarize` builds one results
dict; `to_markdown`, `chart_svg` and `write_results` turn it into the README table, a
chart and the three files `docproof eval` leaves behind.

Choices a reader of the numbers should know:

- Every rate is a dict from `rate`: `k` of `n`, the share and its Wilson interval. With
  `n == 0` the share is None, and no table or chart prints a number for it.
- A fix counts only on a record triaged `doc_bug` (rule 1) and only at the level
  `report.json_report.verified_level` returns, V1 or higher. A `fix.level` above what the
  independent rerun showed counts at the lower level, or not at all.
- Triage is scored over every labeled failure that has a record. A failure triage left
  undecided was not labeled correctly, so it counts against accuracy and recall; the same
  rates over the decided failures alone are under `of_decided`.
- A repair session with no price is not a free one. A total is None as soon as one
  session lacks the number; `known` holds the sum over the sessions that reported it.

Review file: a CSV in the style of the label file, columns `id`, `kind`, `agree`, `note`.
`kind` is `fix` or `abstention`. For a fix, `agree` is `yes` when the fixed snippet still
does what the original was meant to do, and `no` when the fix changed what it does (a
false fix). For an abstention ("not sure", handed to a person), `agree` is `yes` when the
case really was unclear. The last row for an id and kind wins.

The Markdown and the chart take their words from this module and their numbers from the
results. The one piece of text that comes from outside, an arm's name, is written as a
code span."""

import csv
import html
import json
import math
from collections import Counter
from pathlib import Path

from docproof.report.json_report import code_span, verified_level
from docproof.sandbox.levels import LEVELS
from docproof.triage.rules import CLASSES

Z95 = 1.96
UNDECIDED = "undecided"  # the triage "class" of a failure that has no triage
REVIEW_COLUMNS = ("id", "kind", "agree", "note")
REVIEW_KINDS = ("fix", "abstention")
HOWS = ("canonical", "request", "judged")
COST_KEYS = (
    "usd",
    "turns",
    "input_tokens",
    "output_tokens",  # thinking tokens included
    "thinking_tokens",
    "cached_input_tokens",
    "seconds",
)
NOT_MEASURED = "not measured"

# The targets of docs/EVALUATION.md. `better` says which side of `value` is the good one.
TARGETS: dict[str, dict] = {
    "triage_accuracy": {"text": "85% or better", "value": 0.85, "better": "higher"},
    "verified_fix_rate": {"text": "70% or better", "value": 0.70, "better": "higher"},
    "maintainer_agreement": {"text": "60% or better", "value": 0.60, "better": "higher"},
    "false_fix_rate": {"text": "Under 5%", "value": 0.05, "better": "lower"},
    "abstention_quality": {"text": "80% or better", "value": 0.80, "better": "higher"},
    "cost_and_speed": {"text": "Reported per ablation arm", "value": None, "better": None},
}
# What a metric with nothing to count is waiting for.
NEEDS: dict[str, str] = {
    "triage_accuracy": "the hand-label CSV that `docproof label` writes, with ids that are "
    "in the records",
    "verified_fix_rate": "a records file that `docproof fix` wrote, in which triage called at "
    "least one failure `doc_bug`",
    "maintainer_agreement": "the scored pairs of the branch-drift backtest",
    "false_fix_rate": "a review CSV (`id,kind,agree,note`) with rows of kind `fix`",
    "abstention_quality": "a review CSV (`id,kind,agree,note`) with rows of kind `abstention`",
    "cost_and_speed": "a records file with `repair` sections, as `docproof fix` writes",
}
LABELS: dict[str, str] = {
    "triage_accuracy": "Triage accuracy",
    "verified_fix_rate": "Verified fix rate",
    "maintainer_agreement": "Maintainer agreement",
    "false_fix_rate": "False fix rate",
    "abstention_quality": "Abstention quality",
    "cost_and_speed": "Cost and speed",
}
RATE_METRICS = tuple(name for name in LABELS if name != "cost_and_speed")

# The README table: a label and where its rate sits under `metrics`. A row with a path
# of one step is a headline and shows the target.
_RATE_ROWS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("Triage accuracy (class)", ("triage_accuracy",)),
    ("Triage: doc bug yes or no", ("triage_accuracy", "doc_bug_accuracy")),
    ("Triage: precision of `doc_bug`", ("triage_accuracy", "precision")),
    ("Triage: recall of `doc_bug`", ("triage_accuracy", "recall")),
    ("Verified fix rate (triaged doc bugs)", ("verified_fix_rate",)),
    ("Verified fix rate (hand-labeled doc bugs)", ("verified_fix_rate", "labeled")),
    ("Maintainer agreement (fixes produced)", ("maintainer_agreement",)),
    ("Maintainer agreement (all pairs)", ("maintainer_agreement", "of_all_pairs")),
    ("False fix rate", ("false_fix_rate",)),
    ("Abstention quality", ("abstention_quality",)),
)
_ARM_RATES = ("triage_accuracy", "verified_fix_rate", "maintainer_agreement")

# Chart geometry, in pixels, and its two sets of colors. The light set is written on the
# elements; the dark set overrides it through CSS where the viewer asks for dark.
_WIDTH = 720
_PLOT_X = 216
_PLOT_W = 320
_VALUE_X = 552
_TOP = 84
_ROW = 48
_BAR = 14
_FONT = "system-ui, -apple-system, 'Segoe UI', sans-serif"
_LIGHT = {
    "surface": "#ffffff",
    "ink": "#191919",
    "quiet": "#666666",
    "grid": "#e7e7e7",
    "axis": "#c2c2c2",
    "bar": "#257de0",
}
_DARK = {
    "surface": "#191919",
    "ink": "#efefef",
    "quiet": "#9c9c9c",
    "grid": "#303030",
    "axis": "#474747",
    "bar": "#338ced",
}


def wilson(successes: int, n: int, z: float = Z95) -> tuple[float, float]:
    """The Wilson score interval for `successes` out of `n`, as (low, high).

    Wilson and not the plain normal interval because the sets are small and the rates sit
    near 0 or 1, where the normal interval leaves the range 0 to 1. No trials say nothing:
    `n == 0` gives (0.0, 1.0)."""
    if n < 0 or not 0 <= successes <= n:
        raise ValueError(f"cannot take {successes} successes out of {n}")
    if n == 0:
        return 0.0, 1.0
    share = successes / n
    scale = 1 + z * z / n
    centre = (share + z * z / (2 * n)) / scale
    half = z * math.sqrt(share * (1 - share) / n + z * z / (4 * n * n)) / scale
    # The ends are exact at 0 of n and n of n; rounding error must not move them.
    low = 0.0 if successes == 0 else max(0.0, centre - half)
    high = 1.0 if successes == n else min(1.0, centre + half)
    return low, high


def rate(successes: int, n: int) -> dict:
    """`successes` of `n` as a share with its Wilson 95% interval. The share is None when
    `n` is 0: there is nothing to divide by, and 0% would be a claim."""
    low, high = wilson(successes, n)
    return {
        "k": successes,
        "n": n,
        "rate": round(successes / n, 6) if n else None,
        "low": round(low, 6),
        "high": round(high, 6),
    }


def triage_accuracy(records: list[dict], labels: dict) -> dict:
    """DocProof's `triage.class` against the hand labels (`label.load_labels`).

    The headline is class accuracy: labeled failures whose triage class equals the hand
    class, over labeled failures that have a record. A failure with no triage counts as
    wrong, under the class "undecided". `precision` and `recall` are those of `doc_bug`,
    with the label's `doc_bug` column as the truth. `of_decided` repeats the rates over
    the failures triage did decide. A label whose id is not in the records, whose target
    is another tool version or whose class is not one of the six is left out and counted."""
    matched, skipped = _match(records, labels)
    confusion: Counter = Counter()
    cells: Counter = Counter()  # tp, fp, fn, tn, and the undecided on each side
    for hand_class, is_doc_bug, record in matched:
        predicted = _triage_class(record) or UNDECIDED
        confusion[hand_class, predicted] += 1
        if predicted == UNDECIDED:
            cells["undecided_doc_bug" if is_doc_bug else "undecided_other"] += 1
        elif predicted == "doc_bug":
            cells["tp" if is_doc_bug else "fp"] += 1
        else:
            cells["fn" if is_doc_bug else "tn"] += 1
    labeled = len(matched)
    undecided = cells["undecided_doc_bug"] + cells["undecided_other"]
    decided = labeled - undecided
    correct = sum(count for (hand, predicted), count in confusion.items() if hand == predicted)
    right_answer = cells["tp"] + cells["tn"]
    real = cells["tp"] + cells["fn"]
    headline = rate(correct, labeled)
    return {
        **headline,
        "class_accuracy": headline,
        "doc_bug_accuracy": rate(right_answer, labeled),
        "precision": rate(cells["tp"], cells["tp"] + cells["fp"]),
        "recall": rate(cells["tp"], real + cells["undecided_doc_bug"]),
        "of_decided": {
            "class_accuracy": rate(correct, decided),
            "doc_bug_accuracy": rate(right_answer, decided),
            "recall": rate(cells["tp"], real),
        },
        "confusion": _nested(confusion),
        "doc_bug_counts": {
            name: cells[name]
            for name in ("tp", "fp", "fn", "tn", "undecided_doc_bug", "undecided_other")
        },
        "labels": len(labels),
        "no_triage": undecided,
        "no_record": skipped["no_record"],
        "other_target": skipped["other_target"],
        "unreadable_labels": skipped["unreadable_label"],
    }


def verified_fix_rate(records: list[dict], labels: dict | None = None) -> dict:
    """Share of doc bugs fixed to V1 or higher.

    The denominator is the records triaged `doc_bug`. The numerator is those of them that
    carry a fix whose verified level is V1 or higher. With `labels`, `labeled` is the same
    count over the records a person labeled as a doc bug, which is the stricter reading
    of "real doc bugs": a doc bug that triage missed is in it, and is not fixed.

    `unverified_fixes` are fixes on doc bugs that nothing proved to V1; `fixes_outside_triage`
    are verified fixes on records triage did not call a doc bug. Neither is ever counted.

    `model_unavailable` are doc bugs whose session failed because the model API refused
    or failed a call before any proposal (`repair.model_unavailable`): they were not
    attempted, so they are left out of the denominator and counted here instead. A
    session cut off after a proposal stays in, as a doc bug not fixed.

    A file in which no record has a `repair` or a `fix` section never went through
    `docproof fix` (a scan, say), so it measures nothing: `n` is 0 and `repair_ran` False."""
    repair_ran = any(_section(record, "repair") or _section(record, "fix") for record in records)
    doc_bugs = [record for record in records if repair_ran and _triage_class(record) == "doc_bug"]
    unavailable = [record for record in doc_bugs if _not_attempted(record)]
    doc_bugs = [record for record in doc_bugs if not _not_attempted(record)]
    levels = Counter(level for record in doc_bugs if (level := _fixed_level(record)))
    result = {
        **rate(sum(levels.values()), len(doc_bugs)),
        "model_unavailable": len(unavailable),
        "by_level": {level: levels[level] for level in LEVELS if levels[level]},
        "unverified_fixes": sum(
            1 for record in doc_bugs if _section(record, "fix") and not _fixed_level(record)
        ),
        "fixes_outside_triage": sum(
            1
            for record in records
            if _triage_class(record) != "doc_bug" and verified_level(record) in LEVELS[1:]
        ),
        "labeled": None,
        "repair_ran": repair_ran,
    }
    if labels is not None:
        matched, skipped = _match(records, labels)
        real = [record for _, is_doc_bug, record in matched if is_doc_bug and repair_ran]
        real = [record for record in real if not _not_attempted(record)]
        result["labeled"] = {
            **rate(sum(1 for record in real if _fixed_level(record)), len(real)),
            "no_record": skipped["no_record"],
            "other_target": skipped["other_target"],
            "unreadable_labels": skipped["unreadable_label"],
        }
    return result


def _not_attempted(record: dict) -> bool:
    """A doc bug whose repair the model API refused before any proposal, and not fixed."""
    repair = _section(record, "repair")
    return repair.get("model_unavailable") is True and not _fixed_level(record)


def maintainer_agreement(scored: list[dict]) -> dict:
    """Share of backtest fixes equivalent to the maintainer's fix.

    `scored` holds one dict per pair: `id`, `agreed` (True, False, or None) and `how`
    (which test settled it: "canonical", "request" or "judged"). `agreed` None is no fix
    produced, except with `how` "judged", where a fix was produced and the judge could not
    tell: that is `judge_unsure`, and it counts as not agreed, so the rate never rises
    because the judge hesitated. The headline is agreement over the fixes produced;
    `of_all_pairs` also counts a pair with no fix as not agreed. `by_how` counts the
    agreed pairs per test and `disagreed_by_how` the pairs a test found different."""
    agreed: Counter = Counter()
    disagreed: Counter = Counter()
    no_fix = unreadable = unsure = 0
    for pair in scored:
        answer = pair.get("agreed") if isinstance(pair, dict) else "unreadable"
        if answer is None and pair.get("how") == "judged":
            unsure += 1
        elif answer is None:
            no_fix += 1
        elif answer is True:
            agreed[_how(pair)] += 1
        elif answer is False:
            disagreed[_how(pair)] += 1
        else:
            unreadable += 1
    yes, no = sum(agreed.values()), sum(disagreed.values()) + unsure
    headline = rate(yes, yes + no)
    return {
        **headline,
        "of_fixes_produced": headline,
        "of_all_pairs": rate(yes, yes + no + no_fix),
        "pairs": yes + no + no_fix,
        "fixes_produced": yes + no,
        "no_fix": no_fix,
        "judge_unsure": unsure,
        "unreadable": unreadable,
        "by_how": _by_how(agreed),
        "disagreed_by_how": _by_how(disagreed),
    }


def load_reviews(path: Path | str) -> list[dict]:
    """The rows of a review CSV (see the module docstring). A missing file is no reviews."""
    path = Path(path)
    if not path.is_file():
        return []
    with path.open(encoding="utf-8", newline="") as handle:
        return [row for row in csv.DictReader(handle) if row.get("id")]


def false_fix_rate(reviews: list[dict]) -> dict:
    """Fixes a person says changed what the snippet does, over the fixes reviewed.

    Reads the rows of kind `fix`; `agree` of `no` is a false fix. `ids` names them."""
    answers, unreadable, other_kind = _answers(reviews, "fix")
    false = sorted(snippet_id for snippet_id, agree in answers.items() if not agree)
    return {
        **rate(len(false), len(answers)),
        "ids": false,
        "unreadable": unreadable,
        "other_kind": other_kind,
    }


def abstention_quality(reviews: list[dict]) -> dict:
    """ "Not sure" cases a person agrees were unclear, over the abstentions reviewed.

    Reads the rows of kind `abstention`; `agree` of `yes` is a justified abstention."""
    answers, unreadable, other_kind = _answers(reviews, "abstention")
    return {
        **rate(sum(answers.values()), len(answers)),
        "unreadable": unreadable,
        "other_kind": other_kind,
    }


def cost_and_speed(records: list[dict]) -> dict:
    """What the repair sessions cost, in total and per verified fix.

    A session is a record with a `repair` section; its numbers are in `repair.cost`. A
    session that fixed nothing was still paid for, so every session is in the totals and
    only the verified fixes are in the divisor.

    `totals[key]` is None unless every session reported that number: a missing price is
    not zero dollars. `known[key]` is the sum over the sessions that did report it and
    `sessions_without[key]` counts the rest. `n` is the number of sessions."""
    costs = [
        _section(_section(record, "repair"), "cost")
        for record in records
        if _section(record, "repair")
    ]
    fixes = sum(1 for record in records if _fixed_level(record))
    known: dict = {}
    without: dict = {}
    for key in COST_KEYS:
        values = [cost[key] for cost in costs if _is_number(cost.get(key))]
        known[key] = _tidy(sum(values)) if values else None
        without[key] = len(costs) - len(values)
    totals = {key: known[key] if costs and not without[key] else None for key in COST_KEYS}
    tokens = (totals["input_tokens"], totals["output_tokens"])
    totals["tokens"] = None if None in tokens else sum(tokens)
    return {
        "n": len(costs),
        "sessions": len(costs),
        "verified_fixes": fixes,
        "totals": totals,
        "known": known,
        "sessions_without": without,
        "sessions_without_price": without["usd"],
        "per_verified_fix": {
            key: _tidy(total / fixes) if fixes and total is not None else None
            for key, total in totals.items()
        },
    }


def summarize(
    records: list[dict],
    *,
    labels: dict | None = None,
    scored: list[dict] | None = None,
    reviews: list[dict] | None = None,
    arms: dict | None = None,
) -> dict:
    """Every metric in one dict, each with its target from docs/EVALUATION.md.

    A metric always has `n`. One with nothing to count has `n` of 0, no rate, and a
    `missing` note that names what it needs. `arms`, the ablation runner's results by arm
    name, is passed through as it is."""
    metrics = {
        "triage_accuracy": triage_accuracy(records, labels or {}),
        "verified_fix_rate": verified_fix_rate(records, labels or None),
        "maintainer_agreement": maintainer_agreement(scored or []),
        "false_fix_rate": false_fix_rate(reviews or []),
        "abstention_quality": abstention_quality(reviews or []),
        "cost_and_speed": cost_and_speed(records),
    }
    for name, metric in metrics.items():
        metric["target"] = dict(TARGETS[name])
        if not metric["n"]:
            metric["missing"] = NEEDS[name]
    results: dict = {"interval": "Wilson, 95%", "metrics": metrics}
    if arms is not None:
        results["arms"] = arms
    return results


def to_markdown(results: dict) -> str:
    """The README table: metric, value with its interval, n and target, then one line for
    each thing the table cannot say (what was not measured and why), then the arms.

    A metric with `n` of 0 reads "not measured"; no rate is ever printed for it."""
    metrics = _section(results, "metrics")
    lines = [
        "| Metric | Value (Wilson 95% interval) | n | Target |",
        "| --- | --- | ---: | --- |",
    ]
    for label, path in _RATE_ROWS:
        metric = _dig(metrics, path)
        target = TARGETS[path[0]]["text"] if len(path) == 1 else ""
        lines.append(_row(label, _rate_text(metric), _n_of(metric), target))
    lines += _cost_rows(_section(metrics, "cost_and_speed"))
    notes = _notes(metrics)
    if notes:
        lines += ["", *notes]
    arms = results.get("arms")
    if isinstance(arms, dict) and arms:
        lines += ["", *_arm_table(arms)]
        arm_notes = _arm_notes(arms)
        if arm_notes:
            lines += ["", *arm_notes]
    return "\n".join(lines) + "\n"


def chart_svg(results: dict) -> str:
    """The rates as an SVG: one horizontal bar per metric on a 0 to 100% axis, its Wilson
    interval as a whisker and its target as a tick. A metric with `n` of 0 has no bar.

    The file needs nothing else: no script, no font and no stylesheet from outside."""
    metrics = _section(results, "metrics")
    rows = [(name, _read_rate(_section(metrics, name))) for name in RATE_METRICS]
    bottom = _TOP + _ROW * len(rows)
    height = bottom + 36
    summary = " ".join(_sentence(name, read) for name, read in rows)
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{_WIDTH}" height="{height}" '
        f'viewBox="0 0 {_WIDTH} {height}" role="img" aria-labelledby="dp-title dp-desc" '
        f'font-family="{_FONT}">',
        f'<title id="dp-title">{_xml("DocProof evaluation")}</title>',
        f'<desc id="dp-desc">{_xml(summary)}</desc>',
        _dark_style(),
        f'<rect class="surface" x="0.5" y="0.5" width="{_WIDTH - 1}" height="{height - 1}" '
        f'rx="8" fill="{_LIGHT["surface"]}" stroke="{_LIGHT["grid"]}"/>',
        _text(16, 30, "DocProof evaluation", size=15, weight=600),
        *_legend(54),
        *_axis(bottom),
    ]
    for index, (name, read) in enumerate(rows):
        parts += _chart_row(name, read, _TOP + _ROW * index + _ROW / 2)
    parts.append("</svg>")
    return "\n".join(parts) + "\n"


def write_results(results: dict, out_dir: Path | str) -> dict[str, Path]:
    """Write `results.json`, `results.md` and `results.svg` into `out_dir`, as UTF-8 with
    `\\n` line ends, and return their paths under "json", "md" and "svg"."""
    out_dir = Path(out_dir)
    # All three are built before any is written, so a failure leaves no half set.
    texts = {
        "json": json.dumps(results, indent=2, ensure_ascii=False) + "\n",
        "md": to_markdown(results),
        "svg": chart_svg(results),
    }
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {name: out_dir / f"results.{name}" for name in texts}
    for name, path in paths.items():
        with path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(texts[name])
    return paths


def _section(record: object, name: str) -> dict:
    """`record[name]` when both are mappings, else an empty dict."""
    value = record.get(name) if isinstance(record, dict) else None
    return value if isinstance(value, dict) else {}


def _word(value: object) -> str:
    return str(value if value is not None else "").strip().casefold()


def _is_number(value: object) -> bool:
    """A count or an amount: a finite number that is not negative, and not a bool."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return False
    return math.isfinite(value) and value >= 0


def _tidy(value: float) -> float:
    """A sum or a quotient without the noise of float arithmetic."""
    return round(value, 6)


def _yes_no(value: object) -> bool | None:
    if isinstance(value, bool):
        return value
    return {"yes": True, "y": True, "no": False, "n": False}.get(_word(value))


def _triage_class(record: dict) -> str | None:
    """The record's triage class, or None when it has none that can be read."""
    triage_class = _section(record, "triage").get("class")
    return triage_class if isinstance(triage_class, str) and triage_class in CLASSES else None


def _fixed_level(record: dict) -> str | None:
    """The level of a fix that counts, or None: the record is triaged `doc_bug` and its
    fix is verified at V1 or higher. The level comes from `verified_level` alone."""
    if _triage_class(record) != "doc_bug":
        return None
    level = verified_level(record)
    return level if level in LEVELS[1:] else None


def _match(records: list[dict], labels: dict) -> tuple[list[tuple[str, bool, dict]], Counter]:
    """Each usable label with its record, as (hand class, hand doc-bug answer, record),
    and a count of the labels left out by reason.

    The label file is keyed by snippet id alone, and the same id exists under each tool
    version, so a label that names another target than its record is not about that run."""
    by_id = {record.get("id"): record for record in records if isinstance(record, dict)}
    matched: list[tuple[str, bool, dict]] = []
    skipped: Counter = Counter()
    for snippet_id, row in labels.items():
        row = row if isinstance(row, dict) else {}
        hand_class = _word(row.get("class"))
        record = by_id.get(snippet_id)
        if hand_class not in CLASSES:
            skipped["unreadable_label"] += 1
        elif record is None:
            skipped["no_record"] += 1
        elif _other_target(row, record):
            skipped["other_target"] += 1
        else:
            answer = _yes_no(row.get("doc_bug"))
            is_doc_bug = answer if answer is not None else hand_class == "doc_bug"
            matched.append((hand_class, is_doc_bug, record))
    return matched, skipped


def _other_target(row: dict, record: dict) -> bool:
    """True when the label and the record each name a target and the two differ."""
    labeled, ran = _word(row.get("target")), _word(record.get("target"))
    return bool(labeled and ran and labeled != ran)


def _nested(confusion: Counter) -> dict:
    """Confusion counts as {hand class: {triage class: count}}, in the order of CLASSES."""
    order = (*CLASSES, UNDECIDED)
    table: dict = {}
    for hand in CLASSES:
        row = {name: confusion[hand, name] for name in order if confusion[hand, name]}
        if row:
            table[hand] = row
    return table


def _how(pair: dict) -> str:
    how = pair.get("how")
    return how if how in HOWS else "unstated"


def _by_how(counts: Counter) -> dict:
    names = (*HOWS, "unstated") if counts["unstated"] else HOWS
    return {name: counts[name] for name in names}


def _answers(reviews: list[dict], kind: str) -> tuple[dict[str, bool], int, int]:
    """The yes or no given to each id in the rows of `kind`, the rows of that kind that
    cannot be read, and the rows whose kind is neither of the two."""
    answers: dict[str, bool] = {}
    unreadable = other_kind = 0
    for row in reviews:
        row = row if isinstance(row, dict) else {}
        row_kind = _word(row.get("kind"))
        if row_kind not in REVIEW_KINDS:
            other_kind += 1
            continue
        if row_kind != kind:
            continue
        snippet_id, agree = row.get("id"), _yes_no(row.get("agree"))
        if not isinstance(snippet_id, str) or not snippet_id or agree is None:
            unreadable += 1
            continue
        answers[snippet_id] = agree
    return answers, unreadable, other_kind


def _dig(metrics: dict, path: tuple[str, ...]) -> dict:
    found: dict = metrics
    for step in path:
        found = _section(found, step)
    return found


def _read_rate(metric: object) -> tuple[int, int, float, float, float] | None:
    """(k, n, rate, low, high) of a rate dict that has something to show, else None.

    Results can come back from a JSON file, so nothing is taken on trust: a rate is shown
    only when `n` is a positive count and the three shares are numbers from 0 to 1."""
    if not isinstance(metric, dict):
        return None
    k, n = metric.get("k"), metric.get("n")
    shares = [metric.get(name) for name in ("rate", "low", "high")]
    if isinstance(n, bool) or not isinstance(n, int) or n <= 0:
        return None
    if isinstance(k, bool) or not isinstance(k, int) or not 0 <= k <= n:
        return None
    if not all(_is_number(share) and share <= 1 for share in shares):
        return None
    return k, n, float(shares[0]), float(shares[1]), float(shares[2])


def _count(metric: dict, name: str) -> int:
    value = metric.get(name)
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else 0


def _percent(share: float) -> str:
    return f"{share * 100:.1f}%"


def _rate_text(metric: object, with_n: bool = False) -> str:
    read = _read_rate(metric)
    if read is None:
        return NOT_MEASURED
    _, n, share, low, high = read
    text = f"{_percent(share)} ({_percent(low)} to {_percent(high)})"
    return f"{text}, n = {n}" if with_n else text


def _n_of(metric: object) -> int:
    read = _read_rate(metric)
    return read[1] if read else 0


def _row(*cells: object) -> str:
    return "| " + " | ".join(str(cell) for cell in cells) + " |"


def _per_fix(cost: dict) -> tuple[str, str, str]:
    """Dollars, tokens and seconds per verified fix, as text."""
    per = _section(cost, "per_verified_fix")
    usd, tokens, seconds = (per.get(name) for name in ("usd", "tokens", "seconds"))
    return (
        f"${usd:.4f}" if _is_number(usd) else NOT_MEASURED,
        f"{round(tokens):,}" if _is_number(tokens) else NOT_MEASURED,
        f"{seconds:.1f}" if _is_number(seconds) else NOT_MEASURED,
    )


def _cost_rows(cost: dict) -> list[str]:
    fixes = _count(cost, "verified_fixes")
    usd, tokens, seconds = _per_fix(cost)
    return [
        _row("Dollars per verified fix", usd, fixes, TARGETS["cost_and_speed"]["text"]),
        _row("Tokens per verified fix", tokens, fixes, ""),
        _row("Seconds per verified fix", seconds, fixes, ""),
    ]


def _notes(metrics: dict) -> list[str]:
    """One line for each thing the table cannot say."""
    notes = []
    unavailable = _count(_section(metrics, "verified_fix_rate"), "model_unavailable")
    for name, label in LABELS.items():
        if name == "verified_fix_rate" and unavailable:
            continue  # the line below says why
        if not _count(_section(metrics, name), "n"):
            notes.append(f"- {label}: not measured. It needs {NEEDS[name]}.")
    if unavailable:
        notes.append(
            f"- Verified fix rate: {unavailable} doc bugs were not attempted because the model "
            "API refused or failed the call (a quota, an overload, an outage), and are left "
            "out of it. Their `repair.reason` says which."
        )
    triage = _section(metrics, "triage_accuracy")
    if _count(triage, "no_triage"):
        notes.append(
            f"- Triage accuracy: {_count(triage, 'no_triage')} of {_count(triage, 'n')} labeled "
            "failures had no triage and count as not labeled correctly."
        )
    left_out = sum(
        _count(triage, name) for name in ("no_record", "other_target", "unreadable_labels")
    )
    if left_out:
        notes.append(
            f"- Triage accuracy: {left_out} labels are left out (no such record, a label for "
            "another tool version, or a class that is not one of the six)."
        )
    cost = _section(metrics, "cost_and_speed")
    if _count(cost, "n") and _count(cost, "sessions_without_price"):
        notes.append(
            f"- Dollars: {_count(cost, 'sessions_without_price')} of {_count(cost, 'n')} repair "
            "sessions reported no price, so no dollar figure is given."
        )
    if _count(cost, "n") and not _count(cost, "verified_fixes"):
        notes.append("- Cost per verified fix: no fix was verified, so there is nothing per fix.")
    return notes


def _arm_table(arms: dict) -> list[str]:
    """One row per ablation arm. An arm is read like a results dict (its `metrics`), or
    like the metrics themselves; whatever it lacks reads "not measured".

    Dollars per verified fix are the arm's own `usd_per_verified_fix` when it has one
    (`eval.ablate`: triage and repair together), so an arm that pays a model to triage is
    not shown at its repair cost alone. Tokens and seconds are the repair sessions'."""
    heads = [LABELS[name] for name in _ARM_RATES]
    heads += [f"{unit} per verified fix" for unit in ("Dollars", "Tokens", "Seconds")]
    lines = ["Per ablation arm:", "", _row("Arm", *heads), _row(*["---"] * (len(heads) + 1))]
    for name, arm in arms.items():
        metrics = _section(arm, "metrics") or (arm if isinstance(arm, dict) else {})
        rates = [_rate_text(_section(metrics, rate_name), with_n=True) for rate_name in _ARM_RATES]
        # The arm's name is the caller's text: a code span keeps it inside its cell.
        cells = [code_span(name) or "(unnamed)", *rates]
        usd, tokens, seconds = _per_fix(_section(metrics, "cost_and_speed"))
        total = arm.get("usd_per_verified_fix") if isinstance(arm, dict) else None
        if _is_number(total):
            usd = f"${total:.4f}"
        lines.append(_row(*cells, usd, tokens, seconds))
    return lines


def _arm_notes(arms: dict) -> list[str]:
    """One line for each arm whose model calls failed, so that its row is not read as what
    its models can do: triage calls that got no usable answer (`triage.errors`), and
    repair sessions the model API refused before any proposal."""
    notes = []
    for name, arm in arms.items():
        if not isinstance(arm, dict):
            continue
        shown = code_span(name) or "(unnamed)"
        errors = _count(_section(arm, "triage"), "errors")
        if errors:
            notes.append(
                f"- {shown}: {errors} of {_count(arm, 'snippets')} triage calls got no usable "
                "answer (the model API refused them, or the reply could not be read). Those "
                "failures count as undecided, so its triage accuracy counts the failed calls too."
            )
        unavailable = _count(_dig(arm, ("metrics", "verified_fix_rate")), "model_unavailable")
        if unavailable:
            sessions = _count(_section(arm, "repair"), "sessions")
            notes.append(
                f"- {shown}: {unavailable} of {sessions} repair sessions were not attempted "
                "because the model API refused the call, and are left out of its verified "
                "fix rate."
            )
    return notes


def _xml(text: object) -> str:
    """`text` as SVG character data or an attribute value: escaped, and without the
    control characters XML cannot carry."""
    kept = "".join(char for char in str(text) if char in "\t\n" or char.isprintable())
    return html.escape(kept, quote=True)


def _px(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def _x(share: float) -> float:
    """Where a share from 0 to 1 sits on the axis."""
    return _PLOT_X + _PLOT_W * min(max(share, 0.0), 1.0)


def _text(
    x: float,
    y: float,
    text: str,
    *,
    size: int = 13,
    quiet: bool = False,
    weight: int | None = None,
    anchor: str | None = None,
) -> str:
    tone = "quiet" if quiet else "ink"
    extra = (f' font-weight="{weight}"' if weight else "") + (
        f' text-anchor="{anchor}"' if anchor else ""
    )
    return (
        f'<text class="{tone}" x="{_px(x)}" y="{_px(y)}" font-size="{size}" '
        f'fill="{_LIGHT[tone]}"{extra}>{_xml(text)}</text>'
    )


def _line(x1: float, y1: float, x2: float, y2: float, tone: str, width: float) -> str:
    """A straight line. `tone` is "mark" (ink), "halo" (surface), "grid" or "axis"."""
    color = {"mark": _LIGHT["ink"], "halo": _LIGHT["surface"]}.get(tone) or _LIGHT[tone]
    return (
        f'<line class="{tone}" x1="{_px(x1)}" y1="{_px(y1)}" x2="{_px(x2)}" y2="{_px(y2)}" '
        f'stroke="{color}" stroke-width="{_px(width)}"/>'
    )


def _dark_style() -> str:
    rules = [
        f".surface{{fill:{_DARK['surface']};stroke:{_DARK['grid']}}}",
        f".halo{{stroke:{_DARK['surface']}}}",
        f".ink{{fill:{_DARK['ink']}}}",
        f".mark{{stroke:{_DARK['ink']}}}",
        f".quiet{{fill:{_DARK['quiet']}}}",
        f".grid{{stroke:{_DARK['grid']}}}",
        f".axis{{stroke:{_DARK['axis']}}}",
        f".bar{{fill:{_DARK['bar']}}}",
    ]
    return "<style>@media (prefers-color-scheme: dark){" + "".join(rules) + "}</style>"


def _bar(share: float, cy: float) -> str:
    """The bar from 0 to `share`: square at the baseline, rounded at the data end."""
    width = _x(share) - _PLOT_X
    if width <= 0:
        return ""
    top, end, r = cy - _BAR / 2, _PLOT_X + width, min(4.0, width)
    path = (
        f"M{_px(_PLOT_X)},{_px(top)} H{_px(end - r)} Q{_px(end)},{_px(top)} "
        f"{_px(end)},{_px(top + r)} V{_px(top + _BAR - r)} Q{_px(end)},{_px(top + _BAR)} "
        f"{_px(end - r)},{_px(top + _BAR)} H{_px(_PLOT_X)} Z"
    )
    return f'<path class="bar" d="{path}" fill="{_LIGHT["bar"]}"/>'


def _whisker(low: float, high: float, cy: float) -> list[str]:
    """The interval: a line from `low` to `high` with a cap at each end."""
    x1, x2 = _x(low), _x(high)
    return [
        _line(x1, cy, x2, cy, "mark", 1.5),
        _line(x1, cy - 5, x1, cy + 5, "mark", 1.5),
        _line(x2, cy - 5, x2, cy + 5, "mark", 1.5),
    ]


def _target_tick(share: float, cy: float) -> list[str]:
    """The target: a tick taller than the bar, with a small triangle on top so it is not
    taken for the end of a whisker."""
    x = _x(share)
    points = f"{_px(x - 4)},{_px(cy - 17)} {_px(x + 4)},{_px(cy - 17)} {_px(x)},{_px(cy - 11)}"
    return [
        _line(x, cy - 12, x, cy + 12, "halo", 4.5),
        _line(x, cy - 12, x, cy + 12, "mark", 2),
        f'<polygon class="ink" points="{points}" fill="{_LIGHT["ink"]}"/>',
    ]


def _legend(y: float) -> list[str]:
    """What each mark means. There is one series, so marks are told apart by shape."""
    return [
        f'<rect class="bar" x="16" y="{_px(y - 9)}" width="18" height="8" rx="2" '
        f'fill="{_LIGHT["bar"]}"/>',
        _text(40, y, "measured rate", size=11, quiet=True),
        *_whisker_glyph(136, y - 5),
        _text(166, y, "Wilson 95% interval", size=11, quiet=True),
        _line(296, y - 11, 296, y + 1, "mark", 2),
        f'<polygon class="ink" points="292,{_px(y - 15)} 300,{_px(y - 15)} 296,{_px(y - 9)}" '
        f'fill="{_LIGHT["ink"]}"/>',
        _text(306, y, "target", size=11, quiet=True),
    ]


def _whisker_glyph(x: float, cy: float) -> list[str]:
    return [
        _line(x, cy, x + 22, cy, "mark", 1.5),
        _line(x, cy - 4, x, cy + 4, "mark", 1.5),
        _line(x + 22, cy - 4, x + 22, cy + 4, "mark", 1.5),
    ]


def _axis(bottom: float) -> list[str]:
    """Gridlines at every quarter, the baseline at 0, and their labels under the plot."""
    parts = []
    for quarter in range(5):
        x = _x(quarter / 4)
        parts.append(_line(x, _TOP - 4, x, bottom, "grid" if quarter else "axis", 1))
        parts.append(
            _text(x, bottom + 16, f"{quarter * 25}%", size=11, quiet=True, anchor="middle")
        )
    return parts


def _chart_row(name: str, read: tuple | None, cy: float) -> list[str]:
    """One metric: its name and target on the left, its marks on the axis and its numbers
    on the right. The numbers are also in a `title`, shown on hover where SVG allows it."""
    target = TARGETS[name]
    parts = [
        f"<g><title>{_xml(_sentence(name, read))}</title>",
        _text(16, cy - 2, LABELS[name]),
        _text(16, cy + 14, f"target: {target['text'].lower()}", size=11, quiet=True),
    ]
    if read is None:
        parts.append(_text(_VALUE_X, cy + 4, NOT_MEASURED, size=12, quiet=True))
    else:
        _, n, share, low, high = read
        parts += [
            _bar(share, cy),
            *_whisker(low, high, cy),
            _text(_VALUE_X, cy - 2, _percent(share), weight=600),
            _text(
                _VALUE_X,
                cy + 14,
                f"{_percent(low)} to {_percent(high)}, n = {n}",
                size=11,
                quiet=True,
            ),
        ]
    parts += [*_target_tick(target["value"], cy), "</g>"]
    return [part for part in parts if part]


def _sentence(name: str, read: tuple | None) -> str:
    """One metric in words, for a reader who cannot see the chart."""
    target = f"target: {TARGETS[name]['text'].lower()}"
    if read is None:
        return f"{LABELS[name]}: {NOT_MEASURED} ({target})."
    _, n, share, low, high = read
    return (
        f"{LABELS[name]}: {_percent(share)}, 95% interval {_percent(low)} to "
        f"{_percent(high)}, n = {n} ({target})."
    )
