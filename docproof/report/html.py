"""Static HTML report with before-and-after run logs, verification level and evidence
chunks side by side (FR-9).

`render(report)` is the third rendering of the dict `json_report.build_report` returns,
next to the JSON and the Markdown summary. It decides nothing: statuses, levels, reasons
and counts are shown as the dict gives them. The page has five parts: the totals, one card
per fix, the human queue, the text the injection screen withheld with the audit summary,
and everything else in collapsed tables.

Every value in the dict may be text from the scanned docs or from the model, so:

- every value goes through `_esc` (cleaned, then `html.escape`) and lands in a text node.
  No value is ever written into a tag name, an attribute, a URL, a style or a script. Tag
  names, classes, ids and the `href`s of the in-page links are this module's own words;
- a PR URL or a file name is shown as text, never as a link;
- the page has no script and asks for nothing from anywhere; its Content-Security-Policy
  says so (`CSP`), so even a markup bug here could not run or load anything.

SR-7 on the page: the only level shown for a fix is the report's `fix.level`. A fix is
styled as verified only when its status is one of `VERIFIED` and that level is V1 or
above; a status that claims more than the level supports is shown as "can't verify".
Status words come from `_STATUS`, never from the free text of an entry, so no label can
name a level the dict does not give.

Some things FR-9 asks for are read from keys the report entry does not carry yet: the
snippet as documented (`code`), the intent score (`fix.intent_p`), the reruns of the fix
(`verify.runs`) and the withheld pieces (`screen.withheld`). Each is shown when it is
there and said to be missing when it is not; nothing is read from the records.

The same dict always gives the same bytes: nothing here reads the clock or the
environment, and every list keeps the order the dict has."""

import difflib
import html
import re
from pathlib import Path

from docproof.report.json_report import level_label
from docproof.sandbox.levels import LEVELS

CSP = "default-src 'none'; style-src 'unsafe-inline'"
# The statuses of a fix that was verified at a level, whatever a person then said.
VERIFIED = ("fixed", "awaiting_approval", "declined")
# Above this many tokens on one side the change is shown without marks: the comparison
# is quadratic in the worst case.
DIFF_TOKENS = 4000
SCREEN_TOOL = "injection_screen"  # the audit lines of text withheld from the agent

_TONES = ("ok", "info", "warn", "bad", "cant", "plain")
# status -> (the status in words, the tone of its badge). The words are json_report's.
_STATUS = {
    "passed": ("passed", "ok"),
    "fixed": ("fixed", "ok"),
    "awaiting_approval": ("proposed fix awaiting approval", "info"),
    "declined": ("proposed fix declined", "plain"),
    "doc_bug": ("doc bug, not repaired yet", "warn"),
    "needs_person": ("needs a person", "warn"),
    "cant_verify": ("can't verify", "cant"),
    "not_a_doc_bug": ("not a doc bug", "plain"),
    "undecided": ("undecided", "plain"),
    "skipped": ("skipped", "plain"),
    "not_run": ("not run", "plain"),
}
_QUIET = ("passed", "skipped", "not_run")
# The human queue: (status, heading, what the group is waiting for).
_QUEUE = (
    ("needs_person", "Needs a person", "A person has to decide; the reason is given."),
    (
        "cant_verify",
        "Can't verify",
        "Nothing could check these. None of them is counted or shown as fixed.",
    ),
    (
        "awaiting_approval",
        "Waiting for approval",
        "Verified fixes. Nothing is pushed until a person says yes.",
    ),
)
# Green is kept for what was verified: an opened PR is news, not proof.
_PR_TONES = {"opened": "info", "blocked": "warn", "push_failed": "warn", "pr_failed": "warn"}
_PR_FIELDS = ("url", "repo", "branch", "commit", "approver", "time", "reason")
_DECISION_TONES = {"allow": "plain", "deny": "bad", "ask": "info"}
# The counts a cost section may carry, whichever SDK reported it, in the words shown.
_COSTS = (
    ("turns", "turns"),
    ("input_tokens", "tokens in"),
    ("output_tokens", "tokens out"),
    ("thinking_tokens", "thinking tokens"),
    ("cached_input_tokens", "cached tokens in"),
    ("cache_read_input_tokens", "cached tokens read"),
    ("cache_creation_input_tokens", "cached tokens written"),
)
_TOKENS = re.compile(r"\s+|\S+")
_DOT = " \N{MIDDLE DOT} "  # between the facts of one line

_CSS = """
:root{color-scheme:light dark;--bg:#f5f6f8;--card:#fff;--ink:#1b2129;--muted:#566070;
--line:#d8dce3;--code:#f1f3f6;--ok-bg:#e2f4e7;--ok-ink:#0c5a2a;--ok-line:#6fbd88;
--info-bg:#e4effc;--info-ink:#0e4a86;--info-line:#86b2e6;--warn-bg:#fff2d2;
--warn-ink:#6e4300;--warn-line:#d6a640;--bad-bg:#fde7e5;--bad-ink:#8c1c1c;
--bad-line:#e0938c;--cant-bg:#e9ecf0;--cant-ink:#353e4b;--cant-line:#6f7a8a;
--del-bg:#fbd5d0;--ins-bg:#c9ecd3}
@media (prefers-color-scheme:dark){:root{--bg:#0f1216;--card:#171b21;--ink:#e7eaee;
--muted:#a0aab8;--line:#2d343f;--code:#10141a;--ok-bg:#12301e;--ok-ink:#8fe0a8;
--ok-line:#2f7a4a;--info-bg:#10263f;--info-ink:#a3caf6;--info-line:#2f5f96;
--warn-bg:#382a0b;--warn-ink:#f3c868;--warn-line:#80601c;--bad-bg:#3a1614;
--bad-ink:#f4a8a1;--bad-line:#86332d;--cant-bg:#232932;--cant-ink:#cfd6df;
--cant-line:#7c8797;--del-bg:#5c211d;--ins-bg:#1b4a2b}}
*{box-sizing:border-box}
html{-webkit-text-size-adjust:100%;text-size-adjust:100%}
body{margin:0;background:var(--bg);color:var(--ink);
font:16px/1.5 system-ui,-apple-system,"Segoe UI",Roboto,"Helvetica Neue",Arial,sans-serif}
main{max-width:1180px;margin:0 auto;padding:24px 16px 64px}
h1{font-size:1.7rem;margin:0 0 4px}
h2{font-size:1.3rem;margin:40px 0 6px;padding-top:12px;border-top:1px solid var(--line)}
h3{font-size:1.05rem;margin:0}
h4{font-size:.8rem;margin:0 0 6px;text-transform:uppercase;letter-spacing:.05em}
h4 span{text-transform:none;letter-spacing:0;font-weight:400}
p{margin:6px 0}
.muted{color:var(--muted)}
.count{font-weight:400;color:var(--muted)}
code,pre{font-family:ui-monospace,SFMono-Regular,Menlo,Consolas,"Liberation Mono",monospace;
font-size:.875rem}
code{overflow-wrap:anywhere}
pre{margin:0 0 6px;padding:10px 12px;max-width:100%;overflow-x:auto;white-space:pre;
tab-size:4;background:var(--code);border:1px solid var(--line);border-radius:6px}
pre.wrap{white-space:pre-wrap;overflow-wrap:anywhere}
del{background:var(--del-bg);text-decoration:line-through;border-radius:3px}
ins{background:var(--ins-bg);text-decoration:underline;text-decoration-thickness:2px;
font-weight:700;border-radius:3px}
nav{display:flex;flex-wrap:wrap;gap:6px 18px;margin:14px 0 0}
a{color:var(--info-ink)}
.tiles{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:10px;
margin:14px 0}
.tile{background:var(--card);border:1px solid var(--line);border-radius:8px;
padding:10px 12px;min-width:0}
.tile-n{font-size:1.6rem;font-weight:700;line-height:1.2;overflow-wrap:anywhere}
.tile-l{font-weight:600}
.tile-s{font-size:.82rem;color:var(--muted);overflow-wrap:anywhere}
.pair{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:12px;margin-top:12px}
.pane{min-width:0}
.card{background:var(--card);border:1px solid var(--line);border-radius:10px;
padding:14px 16px;margin:14px 0}
.card-head{display:flex;flex-wrap:wrap;gap:10px 16px;align-items:flex-start;
justify-content:space-between}
.where{min-width:0;flex:1 1 260px}
.badges{display:flex;flex-wrap:wrap;gap:8px;align-items:center}
.level{display:inline-block;padding:5px 12px;border:2px solid;border-radius:8px;
font-size:1.05rem;font-weight:700;white-space:nowrap}
.level b{font-size:1.3rem}
.chip{display:inline-block;padding:2px 9px;border:1px solid;border-radius:999px;
font-size:.82rem;font-weight:600}
.t-ok{background:var(--ok-bg);color:var(--ok-ink);border-color:var(--ok-line)}
.t-info{background:var(--info-bg);color:var(--info-ink);border-color:var(--info-line)}
.t-warn{background:var(--warn-bg);color:var(--warn-ink);border-color:var(--warn-line)}
.t-bad{background:var(--bad-bg);color:var(--bad-ink);border-color:var(--bad-line)}
.t-cant{background:var(--cant-bg);color:var(--cant-ink);border-color:var(--cant-line);
border-style:dashed}
.t-plain{background:transparent;color:var(--ink);border-color:var(--line)}
.tile.t-warn,.tile.t-cant{color:var(--ink);background:var(--card);border-width:2px}
.reason{font-weight:600}
.run{margin:8px 0 4px}
dl{display:grid;grid-template-columns:minmax(90px,auto) minmax(0,1fr);gap:4px 12px;margin:0}
dt{color:var(--muted)}
dd{margin:0;min-width:0;overflow-wrap:anywhere}
ul{margin:6px 0;padding-left:20px}
ul.queue{list-style:none;padding:0;margin:8px 0 20px}
ul.queue li{background:var(--card);border:1px solid var(--line);border-left-width:5px;
border-radius:8px;padding:10px 14px;margin:8px 0}
ul.queue li.q-warn{border-left-color:var(--warn-line)}
ul.queue li.q-cant{border-left-color:var(--cant-line);border-left-style:dashed}
ul.queue li.q-info{border-left-color:var(--info-line)}
.q-head{display:flex;flex-wrap:wrap;gap:6px 12px;align-items:center}
.scroll{overflow-x:auto;margin:8px 0}
table{border-collapse:collapse;width:100%;font-size:.9rem}
table.wide{min-width:680px}
th,td{text-align:left;vertical-align:top;padding:6px 10px;border-bottom:1px solid var(--line);
overflow-wrap:anywhere}
th{font-weight:600;color:var(--muted)}
td.n,th.n{text-align:right;white-space:nowrap}
details{margin:10px 0}
summary{cursor:pointer;font-weight:600;padding:6px 0}
footer{margin-top:40px;font-size:.85rem;color:var(--muted)}
@media (max-width:760px){.pair{grid-template-columns:minmax(0,1fr)}
main{padding:16px 12px 48px}h1{font-size:1.4rem}}
"""


def render(report: dict) -> str:
    """One self-contained HTML page for a report built by `json_report.build_report`."""
    report = _mapping(report)
    snippets = [entry for entry in _list(report.get("snippets")) if isinstance(entry, dict)]
    fixes = [entry for entry in snippets if _mapping(entry.get("fix"))]
    anchors = {id(entry): f"fix-{number}" for number, entry in enumerate(fixes, 1)}
    queue = [(group, _queued(snippets, group[0])) for group in _QUEUE]
    shown = set(anchors) | {id(entry) for _, entries in queue for entry in entries}
    listed = [entry for entry in snippets if id(entry) not in shown]
    rest = [entry for entry in listed if _shown_status(entry) not in _QUIET]
    quiet = [entry for entry in listed if _shown_status(entry) in _QUIET]
    body = [
        _header(report),
        _nav(len(fixes), sum(len(entries) for _, entries in queue), len(rest) + len(quiet)),
        _totals(_mapping(report.get("totals"))),
        _fixes(fixes, anchors),
        _queue(queue, anchors),
        _safety(report.get("audit"), snippets),
        _rest(rest, quiet),
        "<footer><p>DocProof report. A static page: no scripts, nothing loaded from "
        "anywhere. Text quoted from the scanned docs is shown as text.</p></footer>",
    ]
    return (
        '<!DOCTYPE html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
        f'<meta http-equiv="Content-Security-Policy" content="{html.escape(CSP)}">\n'
        '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
        '<meta name="color-scheme" content="light dark">\n'
        f"<title>DocProof report</title>\n<style>{_CSS}</style>\n</head>\n<body>\n<main>\n"
        + "\n".join(part for part in body if part)
        + "\n</main>\n</body>\n</html>\n"
    )


def write_html(report: dict, path: Path | str) -> Path:
    """Write the page for `report` to `path` (UTF-8, `\\n` line ends) and return the path."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(render(report))
    return path


# --- text from the report ---------------------------------------------------------------------


def _text(value: object) -> str:
    """Any value of the report as display text. Line ends become `\\n`, and a character
    that does not print (an escape, a zero-width mark, a direction override, half a
    surrogate pair) becomes U+FFFD, so it can neither hide nor reorder what is shown."""
    if value is None:
        return ""
    text = value if isinstance(value, str) else str(value)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    return "".join(
        char if char in "\n\t" or char.isprintable() else "\N{REPLACEMENT CHARACTER}"
        for char in text
    )


def _esc(value: object) -> str:
    """`value` as inert HTML text. Everything that comes from the report goes through here."""
    return html.escape(_text(value), quote=True)


def _code(value: object) -> str:
    return f"<code>{_esc(value)}</code>"


def _pre(value: object, wrap: bool = True) -> str:
    """A block of quoted text. Code scrolls sideways; logs and evidence wrap."""
    return f'<pre class="wrap">{_esc(value)}</pre>' if wrap else f"<pre>{_esc(value)}</pre>"


def _mapping(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _is_number(value: object) -> bool:
    return isinstance(value, int | float) and not isinstance(value, bool)


def _count(value: object) -> str:
    """A count as the page shows it: `1,234`, or `n/a` when the report has none."""
    if value is None:
        return "n/a"
    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    return _esc(value)


def _usd(value: object) -> str:
    return f"${value:.4f}" if _is_number(value) else "n/a"


def _percent(value: object) -> str:
    return f"{value:.1%}" if _is_number(value) else "n/a"


def _chip(words: str, tone: str) -> str:
    """A small badge. `words` is HTML already; the tone is one of `_TONES`, never data."""
    return f'<span class="chip t-{tone if tone in _TONES else "plain"}">{words}</span>'


def _table(headers: list[str], rows: list[list[str]], wide: bool = True) -> str:
    """A table of cells that are HTML already, in a box that scrolls sideways when it
    must. A header that ends in `#` names a column of numbers."""
    numeric = [header.endswith("#") for header in headers]
    head = "".join(
        _cell("th", header.rstrip("#"), number)
        for header, number in zip(headers, numeric, strict=True)
    )
    lines = [
        "<tr>"
        + "".join(_cell("td", text, number) for text, number in zip(row, numeric, strict=True))
        + "</tr>"
        for row in rows
    ]
    opening = '<table class="wide">' if wide else "<table>"
    return (
        f'<div class="scroll">{opening}<thead><tr>{head}</tr></thead>\n<tbody>\n'
        + "\n".join(lines)
        + "\n</tbody></table></div>"
    )


def _cell(tag: str, text: str, number: bool) -> str:
    return f'<{tag} class="n">{text}</{tag}>' if number else f"<{tag}>{text}</{tag}>"


# --- what the report says about one entry -----------------------------------------------------


def _fix_level(entry: dict) -> str | None:
    """The level the report gives the entry's fix when it counts as verified: V1 or above.
    V0 (it parses, nothing ran it), no level and anything unreadable give None."""
    level = _mapping(entry.get("fix")).get("level")
    return level if isinstance(level, str) and level in LEVELS[1:] else None


def _shown_status(entry: dict) -> str:
    """The entry's status as the page shows it: the report's own, except that a status
    which claims a verified fix with no verified level behind it is shown as can't verify
    (SR-7). `build_report` never writes such an entry; a report edited by hand could."""
    status = entry.get("status")
    status = status if isinstance(status, str) else ""
    if status in VERIFIED and _fix_level(entry) is None:
        return "cant_verify"
    return status


def _status_chip(entry: dict) -> str:
    status = _shown_status(entry)
    words, tone = _STATUS.get(status, (status or "no status", "plain"))
    return _chip(_esc(words), tone)


def _level_badge(entry: dict) -> str:
    """The big badge of a fix card. Green only for a fix whose status and level both say
    verified; a level under a status that is not a verified fix is shown plainly."""
    level = _fix_level(entry)
    if level is None:
        return '<span class="level t-cant">Can&#x27;t verify</span>'
    if _shown_status(entry) in VERIFIED:
        return f'<span class="level t-ok">Verified <b>{_esc(level)}</b></span>'
    return f'<span class="level t-plain">Passed at <b>{_esc(level)}</b></span>'


def _where(entry: dict) -> str:
    """File, line and target of an entry, as text."""
    parts = []
    if entry.get("file") is not None:
        parts.append(_code(entry["file"]))
    if entry.get("line") is not None:
        parts.append(f"line {_esc(entry['line'])}")
    place = ", ".join(parts)
    target = f"target {_code(entry['target'])}" if entry.get("target") is not None else ""
    return _DOT.join(part for part in (place, target) if part)


def _triage(entry: dict) -> str:
    triage_class, rule = entry.get("class"), entry.get("rule")
    parts = [_code(triage_class)] if triage_class is not None else []
    if rule is not None:
        parts.append(f"rule {_code(rule)}")
    return ", ".join(parts)


def _cost(cost: object) -> str:
    """What a repair session cost, in a line; empty when the report has no numbers."""
    cost = _mapping(cost)
    parts = [_usd(cost["usd"])] if _is_number(cost.get("usd")) else []
    parts += [f"{_count(cost[key])} {words}" for key, words in _COSTS if _is_number(cost.get(key))]
    if _is_number(cost.get("seconds")):
        parts.append(f"{cost['seconds']:.1f} seconds")
    if cost.get("partial") is True:
        parts.append("partial: the session did not report all of it")
    return ", ".join(parts)


def _run(label: str, outcome: object, error: object) -> str:
    """One run result: what the tool said and the error text, when there is one."""
    said = _code(outcome) if outcome not in (None, "") else "no run recorded"
    log = _pre(error) if _text(error).strip() else ""
    return f'<p class="run">{label}: {said}</p>{log}'


# --- the page, part by part -------------------------------------------------------------------


def _header(report: dict) -> str:
    targets = ", ".join(
        f"{_code(name)} ({_count(count)})"
        for name, count in _mapping(report.get("targets")).items()
    )
    return (
        "<header><h1>DocProof report</h1>"
        f'<p class="muted">Generated {_esc(report.get("generated")) or "at an unknown time"} by '
        f"docproof {_esc(report.get('docproof')) or '(unknown version)'}. "
        f"Checked against: {targets or 'none'}.</p></header>"
    )


def _nav(fixes: int, queued: int, others: int) -> str:
    return (
        f'<nav><a href="#totals">Totals</a><a href="#fixes">Fixes ({fixes})</a>'
        f'<a href="#queue">Human queue ({queued})</a>'
        '<a href="#safety">Withheld text and audit</a>'
        f'<a href="#rest">Everything else ({others})</a></nav>'
    )


def _tile(label: str, value: str, note: str = "", tone: str = "") -> str:
    tone = f" t-{tone}" if tone in _TONES else ""
    note = f'<div class="tile-s">{note}</div>' if note else ""
    return (
        f'<div class="tile{tone}"><div class="tile-n">{value}</div>'
        f'<div class="tile-l">{label}</div>{note}</div>'
    )


def _totals(totals: dict) -> str:
    """The numbers of the Markdown headline, the ones a reader looks for first as tiles."""
    cost = _mapping(totals.get("cost"))
    levels = ", ".join(
        f"{_count(count)} at {_esc(level)}"
        for level, count in _mapping(totals.get("fixes_by_level")).items()
    )
    per_fix = [
        f"{_usd(totals['usd_per_verified_fix'])} per verified fix"
        if _is_number(totals.get("usd_per_verified_fix"))
        else "",
        f"{_count(totals['tokens_per_verified_fix'])} tokens per verified fix"
        if _is_number(totals.get("tokens_per_verified_fix"))
        else "",
    ]
    tiles = [
        _tile(
            "Commands scanned",
            _count(totals.get("commands")),
            f"{_count(totals.get('blocks'))} code blocks; {_count(totals.get('ran'))} ran",
        ),
        _tile(
            "Passed",
            _count(totals.get("passed")),
            f"{_percent(totals.get('pass_rate'))} of the commands that ran",
        ),
        _tile("Did not pass", _count(totals.get("did_not_pass")), "by class in the table below"),
        _tile("Doc bugs sent to repair", _count(totals.get("doc_bugs"))),
        _tile(
            "Fixes verified",
            _count(totals.get("fixes_verified")),
            "; ".join(
                part
                for part in (levels, f"fix rate {_percent(totals.get('verified_fix_rate'))}")
                if part
            ),
        ),
        _tile(
            "Approved by a person",
            _count(totals.get("fixes_approved")),
            f"PRs opened: {_count(totals.get('prs_opened'))}",
        ),
        _tile("Needs a person", _count(totals.get("needs_person")), "", "warn"),
        _tile("Can't verify", _count(totals.get("cant_verify")), "never counted as fixed", "cant"),
        _tile("Undecided", _count(totals.get("undecided")), "no rule or model classified it"),
        _tile("Repair cost", _usd(cost.get("usd")), "; ".join(part for part in per_fix if part)),
    ]
    if _is_number(totals.get("version_matrix")) and totals["version_matrix"]:
        tiles.append(
            _tile(
                "Valid only for some versions",
                _count(totals.get("version_only")),
                f"of {_count(totals['version_matrix'])} run under every version; "
                "a person says which one the page targets",
                "warn",
            )
        )
    by_status = [
        [_esc(_STATUS[name][0] if name in _STATUS else name), _count(count)]
        for name, count in _mapping(totals.get("by_status")).items()
    ]
    by_class = [
        [_code(name), _count(count)] for name, count in _mapping(totals.get("by_class")).items()
    ]
    by_outcome = [
        [_code(name), _count(count)] for name, count in _mapping(totals.get("by_outcome")).items()
    ]
    more = [
        ["Documented outputs compared", _count(totals.get("outputs_compared"))],
        ["Outputs with keys the model lacks", _count(totals.get("outputs_with_unknown_keys"))],
        ["Repair sessions", _count(totals.get("repair_sessions"))],
        ["Repair cost in full", _cost(cost) or "n/a"],
    ]
    none = '<p class="muted">None.</p>'
    return (
        '<section id="totals"><h2>Totals</h2>\n<div class="tiles">' + "".join(tiles) + "</div>\n"
        '<div class="pair"><div class="pane"><h3>Status of every command</h3>'
        + (_table(["Status", "Commands#"], by_status, wide=False) if by_status else none)
        + '</div><div class="pane"><h3>Triage of the failures</h3>'
        + (_table(["Class", "Commands#"], by_class, wide=False) if by_class else none)
        + "</div></div>\n<details><summary>More totals</summary>"
        + _table(["Measure", "Value#"], more, wide=False)
        + (_table(["Run outcome", "Commands#"], by_outcome, wide=False) if by_outcome else "")
        + "</details></section>"
    )


def _fixes(fixes: list[dict], anchors: dict[int, str]) -> str:
    legend = "".join(f"<li>{_esc(level_label(level))}</li>" for level in LEVELS[1:])
    cards = "\n".join(_card(entry, anchors[id(entry)]) for entry in fixes)
    return (
        f'<section id="fixes"><h2>Fixes <span class="count">{len(fixes)}</span></h2>\n'
        "<p>A fix is labeled with the level it was verified at, never a higher one. "
        "A fix that nothing verified is shown as can&#x27;t verify.</p>\n"
        f'<ul class="muted">{legend}</ul>\n'
        + (cards or '<p class="muted">No fix was proposed.</p>')
        + "</section>"
    )


def _card(entry: dict, anchor: str) -> str:
    """One fix: where it is, the snippet before and after, both runs, the level, the
    evidence and what people and checks said about it."""
    fix = _mapping(entry.get("fix"))
    before, after = _diff(entry.get("code"), fix.get("code"))
    reason = entry.get("reason")
    chunks = [_pre(chunk) for chunk in _list(entry.get("evidence"))]
    return (
        f'<article class="card" id="{anchor}"><div class="card-head"><div class="where">'
        f'<h3>{_code(entry.get("id"))}</h3><p class="muted">{_where(entry)}</p></div>'
        f'<div class="badges">{_level_badge(entry)}{_status_chip(entry)}</div></div>\n'
        + (f'<p class="reason">Why: {_esc(reason)}</p>\n' if reason else "")
        + '<div class="pair"><div class="pane"><h4>Before <span>as documented</span></h4>'
        + before
        + _run("Run", entry.get("outcome"), entry.get("error"))
        + '</div>\n<div class="pane"><h4>After <span>the proposed fix</span></h4>'
        + after
        + _reruns(entry)
        + '</div></div>\n<div class="pair"><div class="pane"><h4>Evidence</h4>'
        + ("".join(chunks) or '<p class="muted">No evidence chunk is recorded.</p>')
        + '</div>\n<div class="pane"><h4>Checks</h4>'
        + _checks(entry)
        + "</div></div></article>"
    )


def _diff(before: object, after: object) -> tuple[str, str]:
    """The snippet as documented and as fixed, each as a code block, with the tokens only
    the old one has in `<del>` and the tokens only the new one has in `<ins>`. A side the
    report does not carry is said to be missing, and the other is shown unmarked."""
    if not isinstance(before, str) or not isinstance(after, str):
        missing_old = '<p class="muted">The report does not carry the snippet as documented.</p>'
        missing_new = '<p class="muted">No fixed code is recorded.</p>'
        return (
            _pre(before, wrap=False) if isinstance(before, str) else missing_old,
            _pre(after, wrap=False) if isinstance(after, str) else missing_new,
        )
    old, new = _TOKENS.findall(_text(before)), _TOKENS.findall(_text(after))
    if max(len(old), len(new)) > DIFF_TOKENS:
        return _pre(before, wrap=False), _pre(after, wrap=False)
    left, right = [], []
    matcher = difflib.SequenceMatcher(None, old, new, autojunk=False)
    for op, old_from, old_to, new_from, new_to in matcher.get_opcodes():
        same = op == "equal"
        left += [_token(token, "" if same else "del") for token in old[old_from:old_to]]
        right += [_token(token, "" if same else "ins") for token in new[new_from:new_to]]
    return f"<pre>{''.join(left)}</pre>", f"<pre>{''.join(right)}</pre>"


def _token(token: str, mark: str) -> str:
    """One token of a snippet, escaped, in `mark` (`del` or `ins`) unless it is spacing."""
    text = html.escape(token, quote=True)
    return f"<{mark}>{text}</{mark}>" if mark and not token.isspace() else text


def _reruns(entry: dict) -> str:
    """How the fix was checked: the level in words, then each rerun when the report
    carries them."""
    level = _mapping(entry.get("fix")).get("level")
    level = level if isinstance(level, str) and level in LEVELS else None
    lines = [f'<p class="run">Verification: {_esc(level_label(level))}</p>']
    for run in _list(_mapping(entry.get("verify")).get("runs")):
        run = _mapping(run)
        lines.append(
            _run(f"Rerun at {_esc(run.get('level'))}", run.get("outcome"), run.get("error"))
        )
    return "".join(lines)


def _checks(entry: dict) -> str:
    """Triage, the intent score, the approval, the PR, the attempts, the cost and notes."""
    fix = _mapping(entry.get("fix"))
    rows = [("Triage", _triage(entry))]
    if _is_number(fix.get("intent_p")):
        rows.append(("Matches the prose", f"intent score {fix['intent_p']:.2f}"))
    approved = fix.get("approved_by")
    rows.append(("Approved by", _esc(approved) if approved else "nobody yet"))
    rows.append(("Pull request", _pull_request(entry.get("pr"))))
    if fix.get("attempts") is not None:
        rows.append(("Attempts", _esc(fix["attempts"])))
    rows.append(("Cost", _cost(entry.get("cost"))))
    rows += [("Note", _esc(note)) for note in _list(entry.get("notes"))]
    return (
        "<dl>" + "".join(f"<dt>{name}</dt><dd>{text}</dd>" for name, text in rows if text) + "</dl>"
    )


def _pull_request(pr: object) -> str:
    """The state of the PR, with its URL as text: a URL from a record is never a link."""
    pr = _mapping(pr)
    if not pr:
        return ""
    status = pr.get("status")
    tone = _PR_TONES.get(status, "plain") if isinstance(status, str) else "plain"
    parts = [_chip(_esc(status) or "no status", tone)]
    parts += [f"{name} {_code(pr[name])}" for name in _PR_FIELDS if pr.get(name)]
    return " ".join(parts)


def _queued(snippets: list[dict], status: str) -> list[dict]:
    return [entry for entry in snippets if _shown_status(entry) == status]


def _queue(queue: list[tuple[tuple[str, str, str], list[dict]]], anchors: dict[int, str]) -> str:
    """Everything that waits for a person, one group per status. Can't verify is a group
    of its own, in its own dashed grey: it is never listed among what worked."""
    parts = ['<section id="queue"><h2>Human queue</h2>']
    for (status, heading, waiting), entries in queue:
        tone = _STATUS[status][1]
        items = "\n".join(_queue_item(entry, tone, anchors.get(id(entry))) for entry in entries)
        parts.append(
            f'<h3>{_esc(heading)} <span class="count">{len(entries)}</span></h3>'
            f'<p class="muted">{_esc(waiting)}</p>'
            + (f'<ul class="queue">\n{items}\n</ul>' if items else '<p class="muted">None.</p>')
        )
    return "\n".join(parts) + "</section>"


def _queue_item(entry: dict, tone: str, anchor: str | None) -> str:
    reason = entry.get("reason")
    facts = [part for part in (_where(entry), _triage(entry)) if part]
    cost = _cost(entry.get("cost"))
    if cost:
        facts.append(f"cost {cost}")
    lines = [
        f'<div class="q-head">{_code(entry.get("id"))}{_status_chip(entry)}</div>',
        f'<p class="reason">{_esc(reason)}</p>' if reason else "",
        f'<p class="muted">{_DOT.join(facts)}</p>' if facts else "",
    ]
    lines += [f'<p class="muted">Note: {_esc(note)}</p>' for note in _list(entry.get("notes"))]
    if anchor:
        lines.append(f'<p><a href="#{anchor}">See the fix card</a></p>')
    else:
        lines.append(_run("Run", entry.get("outcome"), entry.get("error")))
        chunks = [_pre(chunk) for chunk in _list(entry.get("evidence"))]
        if chunks:
            lines.append(
                f"<details><summary>Evidence ({len(chunks)})</summary>{''.join(chunks)}</details>"
            )
    return f'<li class="q-{tone if tone in _TONES else "plain"}">' + "".join(lines) + "</li>"


def _safety(audit: object, snippets: list[dict]) -> str:
    """What the injection screen kept from the agent, then the audit log: lines per
    decision, the calls that were blocked and the answers people gave."""
    pieces = [
        [
            _code(entry.get("id")),
            f"{_esc(piece.get('where'))}, line {_esc(piece.get('line'))}",
            _code(piece.get("rule")),
            _esc(piece.get("reason")),
            _pre(piece.get("text")),
        ]
        for entry in snippets
        for piece in _list(_mapping(entry.get("screen")).get("withheld"))
        if isinstance(piece, dict)
    ]
    denied = [line for line in _list(_mapping(audit).get("denied")) if isinstance(line, dict)]
    screened = [line for line in denied if line.get("tool") == SCREEN_TOOL]
    parts = ['<section id="safety"><h2>Withheld text and audit log</h2>', "<h3>Withheld text</h3>"]
    parts.append(
        '<p class="muted">Text in a doc that reads as an instruction to an agent is kept out '
        "of the repair agent&#x27;s context and listed here.</p>"
    )
    if pieces:
        parts.append(_table(["Snippet", "Where", "Rule", "Reason", "Text"], pieces))
    if screened:
        rows = [
            [
                _esc(line.get("time")),
                _code(line.get("rule")),
                _esc(line.get("reason")),
                _esc(line.get("result")),
            ]
            for line in screened
        ]
        parts.append("<p>Audit lines of the injection screen:</p>")
        parts.append(_table(["Time", "Rule", "Reason", "Result"], rows))
    if not pieces and not screened:
        parts.append('<p class="muted">This report lists no withheld text.</p>')
    parts.append("<h3>Audit log</h3>")
    parts.append(_audit(audit, [line for line in denied if line.get("tool") != SCREEN_TOOL]))
    return "\n".join(parts) + "</section>"


def _audit(audit: object, blocked: list[dict]) -> str:
    if not isinstance(audit, dict):
        return '<p class="muted">This report was built without an audit log.</p>'
    if audit.get("error"):
        return (
            f"<p>{_chip('not read', 'warn')} {_code(audit.get('path'))}: {_esc(audit['error'])}</p>"
        )
    decisions = _mapping(audit.get("decisions"))
    chips = " ".join(
        _chip(
            f"{_count(count)} {_esc(name)}",
            _DECISION_TONES.get(name, "plain") if isinstance(name, str) else "plain",
        )
        for name, count in decisions.items()
    )
    parts = [
        f"<p>{_count(audit.get('lines'))} lines in {_code(audit.get('path'))}; "
        f"{_count(audit.get('unreadable'))} could not be read. "
        f"By decision: {chips or 'no decisions'}</p>"
    ]
    listed, denies = len(_list(audit.get("denied"))), decisions.get("deny")
    if isinstance(denies, int) and not isinstance(denies, bool) and denies > listed:
        parts.append(
            f'<p class="muted">The report lists the first {listed} of {denies:,} denied lines.</p>'
        )
    cost = _cost(audit.get("cost"))
    if cost:
        parts.append(f"<p>Cost in the log: {cost}</p>")
    parts.append(f'<h3>Blocked calls <span class="count">{len(blocked)}</span></h3>')
    if blocked:
        rows = [
            [
                _esc(line.get("time")),
                _code(line.get("tool")),
                _code(line.get("rule")),
                _esc(line.get("reason")),
                _esc(line.get("result")),
            ]
            for line in blocked
        ]
        parts.append(_table(["Time", "Tool", "Rule", "Reason", "Result"], rows))
    else:
        parts.append('<p class="muted">None.</p>')
    asked = [line for line in _list(audit.get("approvals")) if isinstance(line, dict)]
    parts.append(f'<h3>Answers to approval prompts <span class="count">{len(asked)}</span></h3>')
    if asked:
        rows = [
            [
                _esc(line.get("time")),
                _code(line.get("tool")),
                _esc(line.get("approver")),
                _esc(line.get("result")),
                _esc(line.get("reason")),
            ]
            for line in asked
        ]
        parts.append(_table(["Time", "Action", "Who, when, answer", "Result", "Reason"], rows))
    else:
        parts.append('<p class="muted">None.</p>')
    return "\n".join(parts)


def _rest(rest: list[dict], quiet: list[dict]) -> str:
    """Every other command, in two collapsed tables: the ones that did not pass and need
    no person, then the ones that passed, were skipped or were not run."""
    failed = [
        [
            f"{_code(entry.get('id'))}<br>{_where(entry)}",
            _status_chip(entry),
            _triage(entry),
            _code(entry.get("outcome")) if entry.get("outcome") is not None else "",
            _esc(entry.get("error")),
            _why(entry),
        ]
        for entry in rest
    ]
    calm = [
        [f"{_code(entry.get('id'))}<br>{_where(entry)}", _passed(entry), _why(entry)]
        for entry in quiet
    ]
    return (
        '<section id="rest"><h2>Everything else</h2>\n'
        f"<details><summary>Did not pass, no fix and no person needed ({len(rest)})</summary>"
        + (
            _table(["Snippet", "Status", "Triage", "Run", "Error", "Why and notes"], failed)
            if failed
            else '<p class="muted">None.</p>'
        )
        + f"</details>\n<details><summary>Passed, skipped or not run ({len(quiet)})</summary>"
        + (
            _table(["Snippet", "Status", "Why and notes"], calm)
            if calm
            else '<p class="muted">None.</p>'
        )
        + "</details></section>"
    )


def _passed(entry: dict) -> str:
    """The status of a quiet entry, with the level its run was accepted at."""
    level = entry.get("level")
    level = f" at {_esc(level)}" if isinstance(level, str) and level in LEVELS else ""
    return _status_chip(entry) + level


def _why(entry: dict) -> str:
    lines = [_esc(entry.get("reason"))] if entry.get("reason") else []
    lines += [_esc(note) for note in _list(entry.get("notes"))]
    return "<br>".join(lines)
