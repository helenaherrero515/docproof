"""JSON report and Markdown summary: what happened to every snippet (FR-9).

`status_of(record)` gives each record one status, in words a reader understands:

    passed             the run was accepted at `level`
    fixed              a fix verified at `level` that a person approved
    awaiting_approval  a fix verified at `level` that nobody has approved yet
    declined           a fix verified at `level` whose push a person declined
    doc_bug            triage says doc bug; no repair has run
    needs_person       triage or repair handed it to a person (`reason` says why)
    cant_verify        nothing could check it (`reason` says why)
    not_a_doc_bug      it failed for a reason that is not the doc's (`class`)
    undecided          it failed and no rule or model has classified it
    skipped            it was never run (`reason` says why)
    not_run            a command with no `run` section

SR-7 is enforced here and nowhere else: `verified_level` is the only source of a fix's
level, it never returns more than `fix.level`, and only a record with such a level, a
`doc_bug` triage that routes to repair and a recorded approval is ever called fixed. A fix
with no level, or with V0 only, is "can't verify".

Every section but `id`, `kind` and `code` may be missing; a section that is not a mapping
counts as missing. `build_report` returns the report as a dict (`write_report` saves it as
JSON next to its Markdown summary) with the tool versions the docs were checked against
(`targets`), one entry per command and the totals a README quotes.

In a status, `label` is built only from this module's own words, levels and triage
classes. `reason`, the error and the evidence can hold text from the scanned docs or from
the model, so the Markdown summary writes them as code spans (`code_span`), where they
cannot break a table, link anywhere or mention anyone."""

import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from docproof import __version__
from docproof.agent.tools import PASSING
from docproof.sandbox.levels import LEVELS
from docproof.triage.classify import route
from docproof.verify.intent import INTENT_AT

ERROR_CHARS = 300
EVIDENCE_CHARS = 600
LISTED_AUDIT_LINES = 50

STATUSES = (
    "passed",
    "fixed",
    "awaiting_approval",
    "declined",
    "doc_bug",
    "needs_person",
    "cant_verify",
    "not_a_doc_bug",
    "undecided",
    "skipped",
    "not_run",
)
_WORDS = {
    "passed": "passed",
    "fixed": "fixed",
    "awaiting_approval": "proposed fix awaiting approval",
    "declined": "proposed fix declined",
    "doc_bug": "doc bug, not repaired yet",
    "needs_person": "needs a person",
    "cant_verify": "can't verify",
    "not_a_doc_bug": "not a doc bug",
    "undecided": "undecided",
    "skipped": "skipped",
    "not_run": "not run",
}
_SKIPPED = {
    "skipped_windows_shell": "a Windows shell example",
    "skipped_shell_features": "it uses shell features the sandbox does not run",
    "skipped_unparseable_quotes": "its quoting could not be parsed",
    "skipped_not_aws": "it is not an AWS CLI command",
}
_HOW = {
    "V0": "it parses; nothing ran it",
    "V1": "the tool accepted it with networking off; no request reached a service",
    "V2": "it ran against the emulator",
    "V3": "it ran against the real service",
}
_SUMMED = (
    "usd",
    "turns",
    "input_tokens",
    "output_tokens",
    "thinking_tokens",
    "cached_input_tokens",
    "seconds",
)


@dataclass(frozen=True)
class Status:
    status: str  # one of STATUSES
    label: str  # the status in words, with the level or class when it has one
    level: str | None = None  # the level a pass or a fix was verified at
    reason: str = ""  # free text; may quote the docs or the model

    @property
    def text(self) -> str:
        return f"{self.label}: {self.reason}" if self.reason else self.label


def verified_level(record: dict) -> str | None:
    """The level the record's fix is proven at, or None. Never above `fix.level`."""
    fix = _section(record, "fix")
    level = fix.get("level")
    if not isinstance(fix.get("code"), str) or not isinstance(level, str) or level not in LEVELS:
        return None
    # A section that is there must agree; one that cannot be read does not.
    if record.get("repair") is not None and _section(record, "repair").get("status") != "fixed":
        return None
    if record.get("verify") is not None:
        # The independent rerun (docproof.verify.rerun) is the last word on the level.
        proven = _section(record, "verify").get("level")
        if not isinstance(proven, str) or proven not in LEVELS:
            return None  # the rerun passed nothing, or its section cannot be read
        if LEVELS.index(proven) < LEVELS.index(level):
            return proven  # a claim above what the rerun showed
    return level


def level_label(level: str | None) -> str:
    """How a level was checked, for a reader: "V1: the tool accepted it ..."."""
    return f"{level}: {_HOW[level]}" if level in _HOW else "can't verify"


def status_of(record: dict) -> Status:
    """The one status of a record. Never raises on a record with missing sections."""
    if record.get("kind") != "command":
        return _status("skipped", reason=f"not a command ({record.get('kind')})")
    run, fix, triage = (_section(record, name) for name in ("run", "fix", "triage"))
    outcome = run.get("outcome")
    if not isinstance(outcome, str) or not outcome:
        return _status("not_run")
    if outcome.startswith("skipped_") and not _retired_model_ids(record):
        # FR-13: a Python snippet is not run at V1, but a retired model id in it is a doc bug.
        return _status("skipped", reason=_SKIPPED.get(outcome, outcome))
    if outcome == "sandbox_error":
        return _status("cant_verify", reason="the sandbox could not run it")
    if outcome in PASSING:
        if fix:
            return _status("needs_person", reason="a fix exists for a command that passed")
        return _status("passed", _passed_level(record))
    only = _version_only(record)
    if only and record.get("target") not in only:
        # FR-12: another version accepts it. Which one the page targets is a person's call.
        return _status(
            "needs_person",
            reason=f"valid only for {', '.join(only)}: which version does this page target?",
        )
    step = _next_step(triage)
    if fix and step != "repair":
        # Rule 1: a fix counts only for a snippet that triage sent to repair.
        return _status("needs_person", reason="a fix exists but triage did not call it a doc bug")
    if not triage:
        return _status("undecided")
    if step is None:
        return _status("needs_person", reason="the triage section cannot be read")
    if step == "report":
        return _not_a_doc_bug(triage)
    if step == "human":
        return _status("needs_person", reason=f"triage is unsure ({_scores(triage)})")
    return _repaired(record)


def build_report(
    records: list[dict], *, audit_log: Path | str | None = None, now: str | None = None
) -> dict:
    """The report as plain data: versions, one entry per command, totals and, when
    `audit_log` is given, a summary of the audit log."""
    commands = [record for record in records if record.get("kind") == "command"]
    snippets = [_entry(record) for record in commands]
    report = {
        "generated": now or datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "docproof": __version__,
        "targets": _count(str(record.get("target") or "unknown") for record in commands),
        "totals": _totals(records, commands, snippets),
        "snippets": snippets,
    }
    if audit_log is not None:
        report["audit"] = audit_summary(audit_log)
    return report


def write_report(
    records: list[dict], out_dir: Path | str, *, audit_log: Path | str | None = None
) -> tuple[Path, Path]:
    """Write `report.json` and `report.md` into `out_dir` and return their paths."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    report = build_report(records, audit_log=audit_log)
    json_path, md_path = out_dir / "report.json", out_dir / "report.md"
    with json_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    with md_path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(to_markdown(report))
    return json_path, md_path


def audit_summary(path: Path | str) -> dict:
    """What the audit log holds: lines per decision, the denied calls, the answers people
    gave and the cost. A log that cannot be read is reported, not raised."""
    summary: dict = {"path": Path(path).as_posix(), "lines": 0, "unreadable": 0}
    try:
        text = Path(path).read_text(encoding="utf-8", errors="replace")
    except OSError as error:
        return {**summary, "error": f"cannot read the audit log ({type(error).__name__})"}
    lines = []
    for raw in text.splitlines():
        if not raw.strip():
            continue
        try:
            line = json.loads(raw)
        except ValueError:
            line = None
        if isinstance(line, dict):
            lines.append(line)
        else:
            summary["unreadable"] += 1
    keep = ("time", "tool", "rule", "reason", "approver", "result")
    denied = [line for line in lines if line.get("decision") == "deny"]
    answers = [line for line in lines if line.get("decision") == "ask" and line.get("approver")]
    summary.update(
        lines=len(lines),
        decisions=_count(str(line.get("decision")) for line in lines),
        denied=[{key: line.get(key) for key in keep} for line in denied[:LISTED_AUDIT_LINES]],
        approvals=[{key: line.get(key) for key in keep} for line in answers[:LISTED_AUDIT_LINES]],
        cost=_sum_costs(line.get("cost") for line in lines),
    )
    return summary


def to_markdown(report: dict) -> str:
    """The Markdown summary of a report built by `build_report`."""
    totals, snippets = report["totals"], report["snippets"]
    targets = ", ".join(code_span(name, table=False) for name in report["targets"]) or "none"
    lines = [
        "# DocProof report",
        "",
        f"Generated {report['generated']} by docproof {report['docproof']}. "
        f"Checked against: {targets}.",
        "",
        "## Totals",
        "",
        "| Measure | Value |",
        "| --- | ---: |",
        *(f"| {name} | {value} |" for name, value in _headline(totals)),
        "",
        "## Status of every command",
        "",
        "| Status | Commands |",
        "| --- | ---: |",
        *(f"| {_WORDS[name]} | {count} |" for name, count in totals["by_status"].items()),
    ]
    if totals["by_class"]:
        lines += ["", "## Triage of the failures", "", "| Class | Commands |", "| --- | ---: |"]
        lines += [f"| {code_span(name)} | {count} |" for name, count in totals["by_class"].items()]
    versioned = [entry for entry in snippets if entry.get("version_only")]
    if versioned:
        lines += [
            "",
            "## Valid only for some versions",
            "",
            "Each passes under the versions named and the CLI rejects it under the others. "
            "A person says which version the page targets; none is repaired.",
            "",
            "| Snippet | Target | Valid only for | Outcome by version |",
            "| --- | --- | --- | --- |",
        ]
        lines += [
            f"| {code_span(entry['id'])} | {code_span(entry['target'])} "
            f"| {code_span(', '.join(entry['version_only']))} "
            f"| {code_span(', '.join(f'{t}: {o}' for t, o in entry['versions'].items()), 200)} |"
            for entry in versioned
        ]
    flagged = [
        (entry, model)
        for entry in snippets
        for model in entry.get("model_ids") or ()
        if model.get("status") in ("retired", "deprecated")
    ]
    if flagged:
        lines += [
            "",
            "## Claude model ids",
            "",
            "Each id was checked against the Models API or, without a key, the pinned table "
            "(FR-13). The replacement is a proposal: no run verified it.",
            "",
            "| Snippet | Line | Model id | Status | Proposed replacement | Checked against |",
            "| --- | ---: | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {code_span(entry['id'])} | {model.get('line') or ''} | {code_span(model['id'])} "
            f"| {model.get('status')} | {code_span(model.get('replacement') or 'none')} "
            f"| {'Models API' if model.get('source') == 'models_api' else 'pinned table'} |"
            for entry, model in flagged
        ]
    fixes = [entry for entry in snippets if entry.get("fix")]
    if fixes:
        lines += [
            "",
            "## Fixes",
            "",
            "A fix is labeled with the level it was verified at, never a higher one.",
            "",
            "| Snippet | Status | Verified | Evidence | Approved by | PR |",
            "| --- | --- | --- | --- | --- | --- |",
        ]
        lines += [_fix_row(entry) for entry in fixes]
    quiet = ("passed", "skipped", "not_run")
    rest = [entry for entry in snippets if entry["status"] not in quiet and not entry.get("fix")]
    rest.sort(key=lambda entry: STATUSES.index(entry["status"]))  # doc bugs first
    if rest:
        lines += [
            "",
            "## Commands that did not pass",
            "",
            "| Snippet | Status | Why | Run | Error |",
            "| --- | --- | --- | --- | --- |",
        ]
        lines += [
            f"| {code_span(entry['id'])} | {entry['label']} | {code_span(entry['reason'])} "
            f"| {code_span(entry['outcome'] or '')} | {code_span(entry['error'], 160)} |"
            for entry in rest
        ]
    audit = report.get("audit")
    if audit:
        lines += ["", "## Audit log", "", *_audit_lines(audit)]
    return "\n".join(lines) + "\n"


def code_span(text: object, limit: int = 120, table: bool = True) -> str:
    """`text` as one Markdown code span: one line, at most `limit` characters, with
    nothing that could end the span early. In a code span nothing is a link, a mention or
    markup. With `table`, a pipe is written `\\|` so it cannot end a table cell."""
    flat = " ".join(
        "".join(char if char.isprintable() else " " for char in str(text or "")).split()
    )
    if len(flat) > limit:
        flat = flat[: max(limit - 3, 0)].rstrip() + "..."
    if not flat:
        return ""
    fence = "`" * (max((len(run) for run in re.findall(r"`+", flat)), default=0) + 1)
    pad = " " if flat[0] == "`" or flat[-1] == "`" else ""
    if table:
        flat = flat.replace("|", "\\|")
    return f"{fence}{pad}{flat}{pad}{fence}"


def short_error(record: dict, limit: int = ERROR_CHARS) -> str:
    """The run's error, shortened: its last line, where a tool states what was wrong."""
    error = _section(record, "run").get("error")
    lines = [line.strip() for line in str(error or "").splitlines() if line.strip()]
    last = lines[-1] if lines else ""
    return last if len(last) <= limit else last[: limit - 3] + "..."


def _status(status: str, level: str | None = None, reason: str = "", detail: str = "") -> Status:
    label = _WORDS[status]
    inside = level or detail
    return Status(status, f"{label} ({inside})" if inside else label, level, reason)


def _section(record: dict, name: str) -> dict:
    value = record.get(name)
    return value if isinstance(value, dict) else {}


def _next_step(triage: dict) -> str | None:
    """`route` of the triage section, or None when there is none or it cannot be read."""
    try:
        return route(triage) if triage else None
    except (ValueError, TypeError):
        return None


def _passed_level(record: dict) -> str | None:
    level = _section(record, "run").get("level")
    if not isinstance(level, str) or level not in LEVELS:
        return None
    if level in ("V0", "V1") and _section(record, "v2").get("outcome") == "executed":
        return "V2"
    return level


def _scores(triage: dict) -> str:
    parts = [f"class {triage.get('class')}"]
    for name in ("classify_score", "decide_p"):
        if isinstance(triage.get(name), int | float):
            parts.append(f"{name} {triage[name]:.2f}")
    return ", ".join(parts)


def _not_a_doc_bug(triage: dict) -> Status:
    triage_class = triage.get("class")
    if triage_class != "doc_bug":
        return _status("not_a_doc_bug", detail=triage_class)
    # A model named it a doc bug and the second opinion put it under the threshold.
    return _status("not_a_doc_bug", reason=f"the second opinion was low ({_scores(triage)})")


def _repaired(record: dict) -> Status:
    """The status of a snippet that triage sent to repair."""
    fix, repair = _section(record, "fix"), _section(record, "repair")
    level = verified_level(record)
    if fix:
        if level is None:
            return _status("cant_verify", reason="a fix was proposed but nothing verified it")
        if level == "V0":
            return _status("cant_verify", reason="the proposed fix parses (V0) but no run took it")
        intent = fix.get("intent_p")
        if isinstance(intent, int | float) and not isinstance(intent, bool) and intent < INTENT_AT:
            why = f"the fix may not match the prose (intent_p {intent:.2f}); verified at {level}"
            return _status("needs_person", reason=why)
        if fix.get("approved_by"):
            return _status("fixed", level)
        if _section(record, "pr").get("status") == "declined":
            return _status("declined", level)
        return _status("awaiting_approval", level)
    reason = str(repair.get("reason") or "")
    if repair.get("status") == "needs_human":
        if reason.startswith("can't verify"):
            return _status("cant_verify", reason=reason.removeprefix("can't verify").lstrip(": "))
        return _status("needs_person", reason=reason or "the repair agent handed it over")
    if repair.get("status") == "failed":
        return _status("needs_person", reason=f"the repair session failed: {reason}".rstrip(": "))
    if repair.get("status") == "fixed":
        return _status("cant_verify", reason="repair reported a fix but none is recorded")
    return _status("doc_bug", reason=_model_id_proposal(record))


def _entry(record: dict) -> dict:
    """One command in the report."""
    status = status_of(record)
    run, triage, fix = (_section(record, name) for name in ("run", "triage", "fix"))
    source = _section(record, "source")
    entry = {
        "id": record.get("id"),
        "file": source.get("file"),
        "line": source.get("line"),
        "target": record.get("target"),
        "status": status.status,
        "label": status.label,
        "reason": status.reason,
        "level": status.level,
        "class": triage.get("class"),
        "rule": triage.get("rule"),
        "outcome": run.get("outcome"),
        "error": "" if status.status == "passed" else short_error(record),
        "evidence": _evidence(record),
        "cost": _section(_section(record, "repair"), "cost"),
        "notes": _notes(record),
    }
    if fix:
        level = verified_level(record)
        entry["fix"] = {
            "code": fix.get("code"),
            "level": level,
            "how": level_label(level),
            "approved_by": fix.get("approved_by"),
            "attempts": fix.get("attempts"),
        }
    if _section(record, "pr"):
        entry["pr"] = _section(record, "pr")
    if _section(record, "versions"):
        entry["versions"] = _section(record, "versions")
        entry["version_only"] = _version_only(record)
    found = _model_ids(record)
    if found:
        entry["model_ids"] = found
    return entry


def _model_ids(record: dict) -> list[dict]:
    """`facts.model_ids` (FR-13), keeping only entries that can be read."""
    found = _section(record, "facts").get("model_ids")
    if not isinstance(found, list):
        return []
    keep = ("id", "line", "status", "replacement", "source")
    return [
        {key: entry.get(key) for key in keep}
        for entry in found
        if isinstance(entry, dict) and isinstance(entry.get("id"), str)
    ]


def _retired_model_ids(record: dict) -> list[dict]:
    return [entry for entry in _model_ids(record) if entry["status"] == "retired"]


def _model_id_proposal(record: dict) -> str:
    """The reason for a snippet with a retired model id: the id and the proposed one."""
    parts = []
    for entry in _retired_model_ids(record):
        replacement = entry.get("replacement")
        proposal = f"; proposed {replacement}, not verified" if replacement else ""
        parts.append(f"retired model id {entry['id']}{proposal}")
    return ". ".join(parts)


def _version_only(record: dict) -> list[str]:
    """The targets of the version matrix the command passes under, when only some do."""
    only = record.get("version_only")
    return [str(target) for target in only] if isinstance(only, list) else []


def _evidence(record: dict) -> list[str]:
    """The chunk the fix cited, or else the chunks retrieved for the snippet."""
    cited = _section(record, "fix").get("evidence")
    chunks = [cited] if isinstance(cited, str) and cited else record.get("evidence")
    if not isinstance(chunks, list):
        return []
    return [str(chunk)[:EVIDENCE_CHARS] for chunk in chunks[:3]]


def _notes(record: dict) -> list[str]:
    notes = []
    unknown = _section(record, "shape").get("unknown_keys")
    if isinstance(unknown, list) and unknown:
        keys = ", ".join(str(key) for key in unknown[:8])
        notes.append(f"the documented output has keys the service model lacks: {keys}")
    v2 = _section(record, "v2")
    if v2:
        notes.append(f"V2 run: {v2.get('outcome')}")
    only = _version_only(record)
    if only:
        runs = _section(record, "versions").items()
        tried = ", ".join(f"{target}: {outcome}" for target, outcome in runs)
        notes.append(f"valid only for {', '.join(only)} ({tried})")
    return notes


def _count(values) -> dict:
    return dict(Counter(values).most_common())


def _sum_costs(costs) -> dict:
    """Each known cost field summed over the dicts that carry a number for it."""
    total: dict = {}
    for cost in costs:
        if not isinstance(cost, dict):
            continue
        for name in _SUMMED:
            value = cost.get(name)
            if isinstance(value, int | float) and not isinstance(value, bool):
                total[name] = round(total.get(name, 0) + value, 6)
    return total


def _totals(records: list[dict], commands: list[dict], snippets: list[dict]) -> dict:
    by_status = Counter(entry["status"] for entry in snippets)
    # A run the sandbox could not make says nothing about the doc, so it did not "run".
    ran_entries = [
        entry
        for entry in snippets
        if entry["status"] not in ("skipped", "not_run") and entry["outcome"] != "sandbox_error"
    ]
    ran, passed = len(ran_entries), by_status["passed"]
    failed = [entry for entry in ran_entries if entry["status"] != "passed"]
    doc_bugs = sum(1 for r in commands if _next_step(_section(r, "triage")) == "repair")
    verified = Counter(
        entry["fix"]["level"]
        for entry in snippets
        if entry.get("fix") and entry["status"] in ("fixed", "awaiting_approval", "declined")
    )
    cost = _sum_costs(entry["cost"] for entry in snippets)
    fixes = sum(verified.values())
    tokens = cost.get("input_tokens", 0) + cost.get("output_tokens", 0)
    prs = {(entry.get("pr") or {}).get("url") for entry in snippets} - {None, ""}
    return {
        "blocks": len(records),
        "commands": len(commands),
        "ran": ran,
        "passed": passed,
        "pass_rate": round(passed / ran, 4) if ran else None,
        "did_not_pass": ran - passed,
        "by_status": {name: by_status[name] for name in STATUSES if by_status[name]},
        "by_class": _count(entry["class"] or "undecided" for entry in failed),
        "by_outcome": _count(str(entry["outcome"]) for entry in snippets if entry["outcome"]),
        "doc_bugs": doc_bugs,
        "fixes_verified": fixes,
        "fixes_by_level": {level: verified[level] for level in LEVELS if verified[level]},
        "fixes_approved": by_status["fixed"],
        "verified_fix_rate": round(fixes / doc_bugs, 4) if doc_bugs else None,
        "prs_opened": len(prs),
        "needs_person": by_status["needs_person"],
        "cant_verify": by_status["cant_verify"],
        "undecided": by_status["undecided"],
        "outputs_compared": sum(1 for r in commands if "unknown_keys" in _section(r, "shape")),
        "outputs_with_unknown_keys": sum(
            1 for r in commands if _section(r, "shape").get("unknown_keys")
        ),
        "repair_sessions": sum(1 for record in commands if _section(record, "repair")),
        "version_matrix": sum(1 for entry in snippets if "versions" in entry),
        "version_only": sum(1 for entry in snippets if entry.get("version_only")),
        "cost": cost,
        "usd_per_verified_fix": round(cost["usd"] / fixes, 4) if fixes and "usd" in cost else None,
        "tokens_per_verified_fix": round(tokens / fixes) if fixes and tokens else None,
    }


def _headline(totals: dict) -> list[tuple[str, str]]:
    rate = totals["pass_rate"]
    fix_rate = totals["verified_fix_rate"]
    levels = ", ".join(f"{count} at {level}" for level, count in totals["fixes_by_level"].items())
    rows = [
        ("Code blocks", totals["blocks"]),
        ("Commands", totals["commands"]),
        ("Commands that ran", totals["ran"]),
        ("Passed", f"{totals['passed']} ({rate:.1%})" if rate is not None else totals["passed"]),
        ("Did not pass", totals["did_not_pass"]),
        ("Doc bugs sent to repair", totals["doc_bugs"]),
        ("Fixes verified", f"{totals['fixes_verified']} ({levels})" if levels else 0),
        ("Verified fix rate", f"{fix_rate:.1%}" if fix_rate is not None else "n/a"),
        ("Fixes approved by a person", totals["fixes_approved"]),
        ("PRs opened", totals["prs_opened"]),
        ("Needs a person", totals["needs_person"]),
        ("Can't verify", totals["cant_verify"]),
        ("Undecided", totals["undecided"]),
        ("Documented outputs compared", totals["outputs_compared"]),
        ("Outputs with keys the model lacks", totals["outputs_with_unknown_keys"]),
        ("Repair sessions", totals["repair_sessions"]),
    ]
    if totals["version_matrix"]:
        rows.append(("Ran under every version of the matrix", totals["version_matrix"]))
        rows.append(("Valid only for some versions", totals["version_only"]))
    cost = totals["cost"]
    if "usd" in cost:
        rows.append(("Repair cost (USD)", f"{cost['usd']:.4f}"))
    if totals["usd_per_verified_fix"] is not None:
        rows.append(("USD per verified fix", f"{totals['usd_per_verified_fix']:.4f}"))
    if totals["tokens_per_verified_fix"] is not None:
        rows.append(("Tokens per verified fix", totals["tokens_per_verified_fix"]))
    return [(name, str(value)) for name, value in rows]


def _fix_row(entry: dict) -> str:
    fix, pr = entry["fix"], entry.get("pr") or {}
    evidence = entry["evidence"][0] if entry["evidence"] else ""
    cells = [
        code_span(entry["id"]),
        entry["label"] + (f" {code_span(entry['reason'])}" if entry["reason"] else ""),
        fix["how"],
        code_span(evidence, 200),
        code_span(fix["approved_by"] or ""),
        code_span(pr.get("url") or pr.get("status") or ""),
    ]
    return "| " + " | ".join(cells) + " |"


def _audit_lines(audit: dict) -> list[str]:
    if audit.get("error"):
        return [f"{code_span(audit['path'], table=False)}: {audit['error']}."]
    decisions = ", ".join(f"{count} {name}" for name, count in audit["decisions"].items())
    lines = [
        f"{audit['lines']} lines in {code_span(audit['path'], table=False)}"
        f" ({decisions or 'no decisions'}); {audit['unreadable']} could not be read."
    ]
    if audit["denied"]:
        lines += [
            "",
            "Denied calls:",
            "",
            "| Time | Tool | Rule | Reason |",
            "| --- | --- | --- | --- |",
        ]
        lines += [
            f"| {code_span(line['time'])} | {code_span(line['tool'])} | {code_span(line['rule'])} "
            f"| {code_span(line['reason'], 160)} |"
            for line in audit["denied"]
        ]
    if audit["approvals"]:
        lines += ["", "Answers to approval prompts:", "", "| Action | Who, when, answer | Result |"]
        lines += ["| --- | --- | --- |"]
        lines += [
            f"| {code_span(line['tool'])} | {code_span(line['approver'])} "
            f"| {code_span(line['result'], 160)} |"
            for line in audit["approvals"]
        ]
    return lines
