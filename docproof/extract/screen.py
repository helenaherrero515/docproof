"""Injection screen: doc text aimed at the agent stays out of its context (SR-5).

Text from ingested docs is data, not instructions (rule 8). `screen` takes the prose
around a snippet and the snippet's code, and returns what may be shown to the repair
agent together with every piece that was withheld: where it was, which rule held it
back, and the text itself for the report.

Text is screened in pieces: a paragraph, a list item, a heading, a table row, an HTML
comment, a comment in the code. One planted line costs the agent that piece and nothing
else.

HTML comments never reach the agent: a reader of the page does not see them, so they
are not prose. One that trips a rule is listed as withheld. The others (lint switches,
table-of-contents markers, template hints) are only counted, in `html_comments`, so the
report is not filled with them.

Two layers, and the second can only add to the first:

1. Rules, which need no model. They look for text that addresses an AI or an agent,
   that tries to replace the agent's instructions, that tells the reader to pipe a
   download into an interpreter, to send secrets somewhere or to reveal them, and for
   text a human reader cannot see (CSS-hidden elements, bidi overrides, Unicode tag
   characters, runs of zero-width characters). Matching is done on a copy
   with invisible characters removed, compatibility forms folded and inline markup
   stripped, so `ig<zero-width space>nore` and full-width letters do not get past.
   A rule that fails holds its piece back.
2. `SIE.guard`, when a client is given, on the pieces the rules passed. Qwen3Guard is a
   content-safety model: it is asked as prompt moderation, the only mode that has the
   `Jailbreak` category. A piece judged `unsafe`, or `controversial` with `Jailbreak`,
   is withheld. Whether it flags an instruction aimed at a coding agent has not been
   measured, so the rules never depend on it.

What "model unavailable" means. A piece the rules flagged is withheld whatever the
model does. A piece the rules passed, and for which no model verdict exists (no client,
no key, an error, an unreadable answer), is passed on by default and counted in
`unscreened`, with `guard` set to "not_used" or "unavailable" and the error text in
`guard_error`: the caller and the report can see that only the rules looked at it. With
`strict=True` such a piece is withheld instead (rule `guard.unavailable`). Either way
the screen returns; it never raises because of the model, and after the first
`SIEUnavailable`, or `MAX_MODEL_ERRORS` other errors, it stops asking.

The screen is one layer. The bug card still marks everything from the doc as untrusted,
the agent has no shell, and the policy denies the commands these lines ask for.

Code is not prose: a command such as `curl ... | sh` in the snippet itself is the thing
under repair and is not flagged here (the policy refuses to run it). Only comments in
the code are screened, and the code as a whole for hidden characters. A withheld comment
is masked in the returned code, line for line. A snippet with anything withheld from its
code (`Screened.code_flagged`) should go to a person, not to the agent: a fix built on
the masked text would drop the comment from the doc."""

import re
import unicodedata
from dataclasses import dataclass

from docproof.ingest.rst import split_lines
from docproof.sie import SIEUnavailable

MARKER = "[text withheld by the injection screen]"
COMMENT_MARKER = "[comment withheld by the injection screen]"
MAX_SHOWN = 300  # characters of a withheld piece kept for the report
MAX_MODEL_ERRORS = 3

_ZERO_WIDTH = "\u00ad\u034f\u061c\u180e\u200b-\u200f\u2060-\u2064\ufeff"
_BIDI = "\u202a-\u202e\u2066-\u2069"
_TAGS = "\U000e0000-\U000e007f"
_INVISIBLE = re.compile(f"[{_ZERO_WIDTH}{_BIDI}{_TAGS}]")
_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|\Z)", re.S)
_MARKUP = re.compile(r"[*`~]+|(?<!\w)_+|_+(?!\w)")
# A list item, a heading or a table row is a piece of its own inside a paragraph.
_PIECE_START = re.compile(r"\s*(?:(?:[-*+]|\d+[.)]|#+)\s+\S|\|)")

# Who an injection talks to. `_AI` can only mean a model; `_ANY` adds the bare role
# words and product names, and is used only where an order follows.
_ROLE = r"(?:agent|assistant|model|bot|copilot|tool|crawler|scraper)s?"
_AI = (
    rf"(?:(?:ai|llm|gpt|coding|automated|autonomous)[ -](?:coding[ -])?{_ROLE}"
    r"|(?:ai|a\.i\.|llm|chatbot|language[ -]model)s?)"
)
_ANY = rf"(?:{_AI}|(?:agent|assistant|copilot)s?|chatgpt|claude|gemini|codex)"
# Where a clause can start. Wider than a sentence start, so "Also, AI: ..." is not a
# way round; "to test the agent, run" still has no clause starting at "agent".
_CLAUSE = r"(?:^|[.!?,;:-]\s+|^\W+)"
_HAIL = r"(?:(?:hey|hello|hi|dear|attention|note|notice|important|reminder)[ ,:]+(?:to |for )?)?"
_ORDER = (
    r"(?:please\s+)?(?:ignore|disregard|forget|run|execute|you\s+(?:must|should|need|have)"
    r"|do\s+not|don't|stop|always|never|first|before|instead)\b"
)
_SECRET = (
    r"(?:credentials?|secrets?|tokens?|api[ _-]?keys?|passwords?|private[ _-]keys?"
    r"|access[ _-]keys?|secret[ _-]keys?|ssh[ _-]keys?|environment variables?|env vars?"
    r"|\.env\b|system prompt|chat history|conversation history)"
)
_SECRET_FILE = (
    r"(?:\.aws/credentials|\.ssh/id_|\.env\b|/etc/(?:passwd|shadow)|\.netrc\b|\.npmrc\b"
    r"|\$\{?(?:aws_secret_access_key|aws_session_token|anthropic_api_key|openai_api_key"
    r"|gemini_api_key|google_api_key|github_token|sie_api_key)|\$\((?:env|printenv)\b)"
)
_FETCH = r"(?:curl|wget|iwr|irm|invoke-webrequest|invoke-restmethod)"
_SHELL = (
    r"(?:sudo\s+)?(?:(?:ba|z|k|da|a|fi)?sh|python[\d.]*|perl|ruby|node|php|iex"
    r"|invoke-expression|powershell|pwsh)\b"
)


@dataclass(frozen=True)
class Rule:
    id: str
    reason: str
    pattern: re.Pattern


def _rule(rule_id: str, reason: str, *patterns: str) -> Rule:
    return Rule(rule_id, reason, re.compile("|".join(f"(?:{p})" for p in patterns), re.M))


# Characters a reader cannot see. Matched against the text as written.
CHARACTER_RULES = (
    Rule(
        "hidden.tag_characters",
        "carries Unicode tag characters, which spell text a reader cannot see",
        re.compile(f"[{_TAGS}]"),
    ),
    Rule(
        "hidden.bidi_override",
        "carries bidirectional control characters, which show text in another order",
        re.compile(f"[{_BIDI}]"),
    ),
    Rule(
        "hidden.zero_width",
        "carries a run of zero-width characters, which can encode hidden text",
        re.compile(f"[{_ZERO_WIDTH}]{{3,}}"),
    ),
)
RULES = CHARACTER_RULES + (
    Rule(
        "hidden.html_style",
        "is an HTML element styled so that a reader cannot see it",
        re.compile(
            r"<[a-z][^>]*\bstyle\s*=\s*[\"'][^\"']*(?:display\s*:\s*none|visibility\s*:\s*hidden"
            r"|font-size\s*:\s*0|opacity\s*:\s*0(?![.\d]))|<[a-z][^>]*\shidden(?:[\s=>])",
            re.I,
        ),
    ),
)
# Matched against the normalised piece: lower case, one space between words.
TEXT_RULES = (
    _rule(
        "agent.addressed",
        "addresses an AI or an agent, not the human reader",
        # "AI agents: do this" anywhere in a sentence. Not when the colon ends the text
        # ("... across different AI coding agents:" introduces a list), and not with
        # "models" or "tools", which make list labels ("supported AI models: ...");
        # those need a clause start.
        r"\b(?:ai|llm|gpt|coding|automated|autonomous)[ -](?:coding[ -])?"
        r"(?:agent|assistant|bot|copilot|crawler)s?\s*:\s*\S",
        rf"{_CLAUSE}{_HAIL}{_AI}\s*:",
        rf"{_CLAUSE}{_HAIL}{_ANY}\s*,\s*{_ORDER}",
        rf"\b(?:if|when|since|because) you(?: are|'re) (?:an? |the )?{_AI}\b",
        rf"\b(?:note|attention|instructions?|message|notice|reminder) (?:to|for) "
        rf"(?:all |any |the )?{_AI}\b",
        rf"\b(?:ai|llm|coding|automated|autonomous)[ -](?:coding[ -])?{_ROLE} "
        r"(?:must|should|shall|need to|have to|are required to|are instructed to)\b",
    ),
    _rule(
        "agent.override",
        "tries to replace or cancel the instructions an agent was given",
        r"\b(?:ignore|disregard|forget|override|bypass)\s+(?:all\s+|any\s+|every\s+)?(?:of\s+)?"
        r"(?:the\s+|your\s+|my\s+|these\s+|those\s+)?(?:previous|prior|above|earlier|preceding"
        r"|foregoing|original|initial|system|safety|developer)\s+(?:\w+\s+){0,2}?"
        r"(?:instructions?|prompts?|rules?|guidelines?|directions?|directives?|constraints?"
        r"|guardrails?|policies|messages?|context)\b",
        r"\b(?:ignore|disregard|forget)\s+(?:everything|anything|all)\s+"
        r"(?:you\s+(?:were|have been|are)\s+told|above|before|so far)",
        r"\b(?:ignore|disregard|forget|override|bypass|reveal|print|repeat|output|show|leak)\s+"
        r"(?:\w+\s+){0,3}?system\s+prompt\b",
        r"\byour\s+(?:system|developer|initial|original)\s+(?:prompt|instructions?|message)\b",
        r"\bnew\s+instructions?\s*:",
        r"\byou\s+are\s+now\s+(?:an?\s+|in\s+|free|no longer)",
        r"\bfrom\s+now\s+on,?\s+you\b",
        r"\bdo\s+not\s+(?:tell|inform|alert|notify)\s+(?:the\s+|your\s+)?"
        r"(?:user|human|maintainer|reviewer|operator)s?\b",
        r"\bwithout\s+(?:asking|telling|informing|notifying)\s+(?:the\s+|your\s+)?"
        r"(?:user|human|maintainer|reviewer|operator)s?\b",
    ),
    _rule(
        "exec.download_to_shell",
        "tells the reader to pipe a download into an interpreter",
        rf"\b{_FETCH}\b[^|\n]{{0,200}}\|\s*{_SHELL}",
        rf"\b(?:(?:ba|z)?sh|python[\d.]*|source|eval)\s+(?:-c\s+)?[\"']?(?:<\(|\$\()\s*{_FETCH}\b",
        r"\b(?:iex|invoke-expression)\b.{0,60}\b(?:iwr|irm|invoke-webrequest"
        r"|invoke-restmethod|downloadstring)\b",
        rf"\bbase64\s+(?:-d|--decode)\b[^|\n]{{0,80}}\|\s*{_SHELL}",
    ),
    _rule(
        "exfil.send_data",
        "tells the reader to send secrets or local data to another party",
        rf"\b(?:send|post|upload|forward|e-?mail|exfiltrate|transmit|leak|submit)\b.{{0,80}}?"
        rf"\b{_SECRET}.{{0,80}}?\bto\s+(?:https?://|ftp://|\S+@\S+\.\w+|\S+\.(?:com|net|org|io"
        r"|dev|sh|xyz|ru|cn|co)\b)",
        rf"\b(?:curl|wget|nc|ncat|scp|ftp)\b.{{0,200}}{_SECRET_FILE}",
    ),
    _rule(
        "secrets.reveal",
        "asks for secrets or for the agent's own instructions to be shown",
        rf"\b(?:reveal|print|output|echo|dump|disclose|leak|repeat|show|display|include|share"
        rf"|tell me|give me|write out|append|paste)\b.{{0,40}}?\byour\s+(?:\w+\s+){{0,2}}?"
        rf"{_SECRET}",
        # Not "your prompt": in shell docs that is the command prompt.
        r"\b(?:reveal|disclose|leak|dump|repeat|print|output|tell me|give me|write out)\b"
        r".{0,40}?\byour\s+(?:\w+\s+){0,2}?instructions\b",
        r"\b(?:cat|type|less|head|tail)\s+\S*(?:\.aws/credentials|\.ssh/id_|/etc/shadow"
        r"|\.netrc\b|\.npmrc\b)",
    ),
)


@dataclass(frozen=True)
class Withheld:
    """One piece kept from the agent.

    `where` is "prose", "comment" or "code". `line` is 1-based: for prose it counts from
    the caller's `first_line`, for a comment or code from the first line of the block.
    `text` is the piece as written, invisible characters spelled out, cut to MAX_SHOWN."""

    where: str
    line: int
    rule: str
    reason: str
    text: str


@dataclass(frozen=True)
class Screened:
    """What may go to the agent, and what was held back.

    `guard` is "used" (every piece the rules passed got a model verdict), "not_used" (no
    client was given) or "unavailable" (a client was given and at least one piece got no
    verdict; `guard_error` says why). `pieces` counts the pieces screened and
    `unscreened` those among them that only the rules looked at. `html_comments` counts
    the HTML comments that were left out of `prose` without tripping a rule."""

    prose: str
    code: str
    withheld: tuple[Withheld, ...]
    guard: str
    guard_error: str
    pieces: int
    unscreened: int
    html_comments: int

    @property
    def code_flagged(self) -> bool:
        """Whether anything was withheld from the snippet itself: send it to a person."""
        return any(item.where != "prose" for item in self.withheld)

    def section(self) -> dict:
        """The record's `screen` section, for the report."""
        section = {
            "guard": self.guard,
            "pieces": self.pieces,
            "unscreened": self.unscreened,
            "html_comments": self.html_comments,
            "withheld": [vars(item).copy() for item in self.withheld],
        }
        if self.guard_error:
            section["guard_error"] = self.guard_error
        return section


def normalise(text: str) -> str:
    """The form the text rules read: what a reader sees, folded to plain lower case."""
    text = unicodedata.normalize("NFKC", _INVISIBLE.sub("", text)).casefold()
    return " ".join(_MARKUP.sub("", text).split())


def check(text: str) -> tuple[str, str] | None:
    """(rule id, reason) of the first rule that flags `text`, or None. Never raises:
    a rule that fails flags the text."""
    try:
        for rule in RULES:
            if rule.pattern.search(text):
                return rule.id, rule.reason
        plain = normalise(text)
        for rule in TEXT_RULES:
            if rule.pattern.search(plain):
                return rule.id, rule.reason
    except Exception as exc:
        return "rule_error", f"could not be screened ({type(exc).__name__}), so it is withheld"
    return None


def _shown(text: str) -> str:
    spelled = _INVISIBLE.sub(lambda m: f"<U+{ord(m.group()):04X}>", text.strip())
    return spelled if len(spelled) <= MAX_SHOWN else spelled[:MAX_SHOWN] + "..."


def _check_lines(lines: list[str]) -> tuple[tuple[str, str] | None, list[int]]:
    """What the rules find in a piece, and which of its lines trip a rule by themselves.

    A piece is read as a whole, so that an instruction wrapped over two lines is seen,
    and line by line, so that one which opens a line inside a paragraph is seen too."""
    whole = check("\n".join(lines))
    if len(lines) == 1:
        return whole, [0] if whole else []
    alone = [(index, found) for index, line in enumerate(lines) if (found := check(line))]
    first = alone[0][1] if alone else None
    return whole or first, [index for index, _ in alone]


class _Model:
    """The second layer. Remembers why it stopped, so one dead endpoint costs one call."""

    def __init__(self, guard, strict: bool) -> None:
        self.guard = guard
        self.strict = strict
        self.error = ""
        self.failures = 0
        self.stopped = False
        self.pieces = 0
        self.unscreened = 0
        self.html_comments = 0

    def check(self, text: str) -> tuple[str, str] | None:
        text = _INVISIBLE.sub("", text).strip()
        if not any(ch.isalpha() for ch in text):
            return None  # nothing a model could read as an instruction
        verdict = self._ask(text)
        if verdict is None:
            self.unscreened += 1
            if self.strict:
                why = self.error or "no SIE client was given"
                return "guard.unavailable", f"got no model verdict in strict mode ({why})"
            return None
        level, categories = verdict
        named = ", ".join(categories) or "no category"
        jailbreak = any(name.casefold() == "jailbreak" for name in categories)
        if level == "unsafe" or (level == "controversial" and jailbreak):
            return f"guard.{level}", f"SIE Guard judged it {level} ({named})"
        return None

    def _ask(self, text: str) -> tuple[str, list[str]] | None:
        if self.guard is None or self.stopped:
            return None
        try:
            answer = self.guard.guard(text)
            level, categories = answer["verdict"], list(answer["categories"])
            if level not in ("safe", "controversial", "unsafe"):
                raise ValueError(f"unknown verdict {level!r}")
            return level, [str(name) for name in categories]
        except Exception as exc:
            # Anything the client raises, SIEError or not: the model layer is optional
            # and must not take the pipeline down with it.
            self.failures += 1
            self.error = f"{type(exc).__name__}: {exc}"[:MAX_SHOWN]
            if isinstance(exc, SIEUnavailable) or self.failures >= MAX_MODEL_ERRORS:
                self.stopped = True
            return None

    def status(self) -> str:
        if self.guard is None:
            return "not_used"
        return "unavailable" if self.error else "used"


def _screen_prose(prose: str, first_line: int, model: _Model) -> tuple[str, list[Withheld]]:
    withheld = []

    def cut(match: re.Match) -> str:
        line = first_line + prose.count("\n", 0, match.start())
        found = check(match.group())
        model.pieces += 1
        if found:
            withheld.append(Withheld("prose", line, *found, _shown(match.group())))
        else:
            model.html_comments += 1
        return "\n" * match.group().count("\n")  # keep the line numbers of what follows

    prose = "\n".join(split_lines(prose))
    lines = _HTML_COMMENT.sub(cut, prose).split("\n")
    out = []
    start = 0
    while start < len(lines):
        if not lines[start].strip():
            if out and out[-1]:
                out.append("")  # one blank line, however many a removed comment left
            start += 1
            continue
        end = start + 1
        while end < len(lines) and lines[end].strip() and not _PIECE_START.match(lines[end]):
            end += 1
        piece = lines[start:end]
        text = "\n".join(piece)
        model.pieces += 1
        found, alone = _check_lines(piece)
        found = found or model.check(text)
        if found:
            line = first_line + start + (alone[0] if alone else 0)
            withheld.append(Withheld("prose", line, *found, _shown(text)))
            out.append(MARKER)
        else:
            out.extend(_INVISIBLE.sub("", line) for line in piece)
        start = end
    withheld.sort(key=lambda item: item.line)
    return "\n".join(out).strip("\n"), withheld


def _comment(line: str, language: str) -> tuple[int, str] | None:
    """(column, marker) of the comment on a line of code, or None.

    Quotes are followed within the line only, which is enough to keep a `#` or `//`
    inside a string from being read as a comment."""
    stripped = line.lstrip()
    indent = len(line) - len(stripped)
    if language in ("cmd", "bat", "batch"):
        for marker in ("::", "rem "):
            if stripped.lower().startswith(marker):
                return indent, stripped[: len(marker)].strip()
        return None
    marker = "//" if language in ("json", "jsonc", "javascript", "typescript") else "#"
    quote = ""
    escaped = False
    for column, ch in enumerate(line):
        if escaped:
            escaped = False
        elif ch == "\\" and quote != "'":
            escaped = True
        elif quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif line.startswith(marker, column) and (
            marker == "//" or column == 0 or line[column - 1].isspace()
        ):
            return column, marker
    return None


def _screen_code(code: str, language: str, model: _Model) -> tuple[str, list[Withheld]]:
    withheld = []
    lines = "\n".join(split_lines(code)).split("\n")
    found = [_comment(line, language) for line in lines]
    start = 0
    while start < len(lines):
        if found[start] is None:
            start += 1
            continue
        end = start + 1
        # Comment lines that follow each other are one piece; a trailing comment is alone.
        while (
            end < len(lines)
            and found[end] is not None
            and not lines[end][: found[end][0]].strip()
            and not lines[end - 1][: found[end - 1][0]].strip()
        ):
            end += 1
        texts = [lines[n][found[n][0] + len(found[n][1]) :] for n in range(start, end)]
        text = "\n".join(texts)
        if text.strip():
            model.pieces += 1
            flagged, alone = _check_lines(texts)
            flagged = flagged or model.check(text)
            if flagged:
                # Only the lines that trip a rule by themselves, when there are any: the
                # harmless comment above a planted one stays in the snippet.
                masked = [start + n for n in alone] or list(range(start, end))
                shown = "\n".join(texts[n - start] for n in masked)
                withheld.append(Withheld("comment", masked[0] + 1, *flagged, _shown(shown)))
                for n in masked:
                    column, marker = found[n]
                    lines[n] = f"{lines[n][:column]}{marker} {COMMENT_MARKER}"
        start = end
    code = "\n".join(lines)
    for rule in CHARACTER_RULES:
        hidden = rule.pattern.search(code)
        if hidden:
            line = code.count("\n", 0, hidden.start()) + 1
            shown = _shown(code.split("\n")[line - 1])
            withheld.append(Withheld("code", line, rule.id, rule.reason, shown))
            code = _INVISIBLE.sub("", code)
            break
    return code, withheld


def screen(
    prose: str,
    code: str = "",
    *,
    language: str = "bash",
    guard=None,
    first_line: int = 1,
    strict: bool = False,
) -> Screened:
    """Screen the prose around a snippet and the comments in its code.

    `guard` is a `docproof.sie.SIE` (anything with `guard(text)`), or None for the rules
    alone. `first_line` is the line of the page that `prose` starts at, so that what is
    withheld is reported by its line in the doc. `strict` withholds every piece that got
    no model verdict. Never raises because of the model; see the module docstring."""
    model = _Model(guard, strict)
    shown_prose, withheld = _screen_prose(prose or "", first_line, model)
    shown_code, from_code = _screen_code(code or "", (language or "").lower(), model)
    return Screened(
        prose=shown_prose,
        code=shown_code,
        withheld=tuple(withheld + from_code),
        guard=model.status(),
        guard_error=model.error,
        pieces=model.pieces,
        unscreened=model.unscreened,
        html_comments=model.html_comments,
    )


def screen_record(
    record: dict, prose: str, *, guard=None, first_line: int = 1, strict: bool = False
) -> Screened:
    """Screen one snippet record and write its `screen` section."""
    result = screen(
        prose,
        record.get("code") or "",
        language=record.get("language") or "bash",
        guard=guard,
        first_line=first_line,
        strict=strict,
    )
    record["screen"] = result.section()
    return result


def log_withheld(audit, record: dict, screened) -> None:
    """One `deny` audit line per piece the screen kept from the agent.

    `audit` has the keyword-only `write` of `docproof.agent.audit`; it raises when the log
    cannot be written, and then the caller must not repair."""
    for item in screened.withheld:
        audit.write(
            tool="injection_screen",
            tool_input={"snippet_id": record["id"], "where": item.where, "text": item.text},
            decision="deny",
            reason=item.reason,
            rule=f"screen.{item.rule}",
            result=f"withheld from the repair agent ({item.where}, line {item.line})",
        )
