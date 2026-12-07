"""Jupyter notebook ingest: one inventory entry per code cell (FR-1).

A notebook is read as nbformat 4 JSON. Every code cell becomes one block, classified as
the Markdown ingester classifies a fence of the notebook's language
(`metadata.language_info.name`, else `metadata.kernelspec.language`, else python), so a
python cell is a python command. Two kinds of code cell are shell, not the kernel's
language, and become bash blocks:

- a cell whose first line is the `%%bash` or `%%sh` cell magic, without that line;
- in a python notebook, a cell whose non-empty lines all start with `!` (IPython's shell
  escape), with the `!` removed. A line after one that ends in `\\` continues it.

Fenced code blocks inside markdown cells are read with the Markdown parser. Raw cells
and outputs are not read.

Ids are numbered across the whole notebook as for any other doc (`<file>#<n>` for
commands, `<file>#<kind><n>` for the rest). `source.line` counts lines in the .ipynb
file itself, at the line where the block's first line of code is stored, so a person can
open the file there; `source.cell` is the 0-based index of the cell. A file that is not
valid JSON or not nbformat 4 raises `NotebookError`."""

import json
import re
from bisect import bisect_right
from json.decoder import scanstring
from pathlib import Path

from docproof.ingest import markdown
from docproof.ingest.rst import to_records

_WS = re.compile(r"[ \t\n\r]*")
_DECODER = json.JSONDecoder()
_SHELL_MAGIC = re.compile(r"%%(?:bash|sh)(?:\s|$)")
_BANG = re.compile(r"(\s*)!!?")
_BACKTICKS = re.compile(r"`+")


class NotebookError(ValueError):
    """The file is not a notebook DocProof can read."""


def parse(source: str | Path, file: str) -> list[dict]:
    """Return one partial snippet record per code cell, and per fenced block in a markdown
    cell, of a notebook. `source` is the notebook's text or a path to it."""
    if isinstance(source, Path):
        source = source.read_text(encoding="utf-8", errors="replace")
    text = source
    # Only CRLF, LF and CR end a line, as in `rst.split_lines`. Raw line breaks are not
    # allowed inside a JSON string, so normalizing them changes no value.
    text = text.removeprefix("﻿").replace("\r\n", "\n").replace("\r", "\n")
    try:
        data = json.loads(text)
    except ValueError as error:
        raise NotebookError(f"not valid JSON: {error}") from None
    if not isinstance(data, dict) or not isinstance(data.get("cells"), list):
        raise NotebookError("not a notebook: no list of cells")
    if data.get("nbformat") != 4:
        raise NotebookError(f"nbformat {data.get('nbformat')!r} is not supported, only 4")
    language = _language(data.get("metadata"))
    sources = _cell_sources(text)
    blocks, cells = [], []
    for index, cell in enumerate(data["cells"]):
        parts = sources.get(index)
        if not isinstance(cell, dict) or not parts:
            continue
        lines = _line_map(parts)
        code = "".join(piece for piece, _ in parts)
        if cell.get("cell_type") == "code":
            found = _code_cell(code, language)
        elif cell.get("cell_type") == "markdown":
            found = [
                (r["source"]["line"], r["kind"], r["language"], r["code"])
                for r in markdown.parse(code, file)
            ]
        else:
            continue
        for line, kind, block_language, block_code in found:
            blocks.append((lines[min(line, len(lines)) - 1], kind, block_language, block_code))
            cells.append(index)
    records = to_records(file, blocks)
    for record, index in zip(records, cells, strict=True):
        record["source"]["cell"] = index
    return records


def _language(metadata) -> str:
    """The notebook's language, lower case; python when the metadata does not say."""
    metadata = metadata if isinstance(metadata, dict) else {}
    for section, key in (("language_info", "name"), ("kernelspec", "language")):
        value = metadata.get(section)
        if isinstance(value, dict) and isinstance(value.get(key), str) and value[key].strip():
            return value[key].strip().lower()
    return "python"


def _code_cell(code: str, language: str) -> list[tuple[int, str, str, str]]:
    """The cell's block as (line in the cell, kind, language, code), or nothing for an
    empty cell. Kind and language come from a fence of the cell's language."""
    lines = code.split("\n")
    skip = 0
    if _SHELL_MAGIC.match(lines[0]):
        lines, language, skip = lines[1:], "bash", 1
    elif language == "python" and (shell := _shell_escapes(lines)) is not None:
        lines, language = shell, "bash"
    body = "\n".join(lines)
    longest = max((len(run) for run in _BACKTICKS.findall(body)), default=0)
    fence = "`" * max(3, longest + 1)
    fenced = markdown.parse(f"{fence}{language}\n{body}\n{fence}\n", "cell")
    # Line 1 of the fenced text is the fence, so line n of it is line n - 1 of `lines`.
    return [(r["source"]["line"] - 1 + skip, r["kind"], r["language"], r["code"]) for r in fenced]


def _shell_escapes(lines: list[str]) -> list[str] | None:
    """The lines with IPython's `!` removed, or None unless every non-empty line starts
    with one (or continues the line before it, which ends in a backslash)."""
    out, continued, seen = [], False, False
    for line in lines:
        if not line.strip():
            out.append(line)
            continued = False
            continue
        if not continued:
            bang = _BANG.match(line)
            if not bang:
                return None
            line, seen = bang[1] + line[bang.end() :], True
        out.append(line)
        continued = line.rstrip().endswith("\\")
    return out if seen else None


def _line_map(parts: list[tuple[str, int]]) -> list[int]:
    """`lines[n]` is the line of the file where line n + 1 of the cell's source starts.

    `parts` are the source's strings with the file line each is stored on; nbformat
    stores one source line per string, but any split is read."""
    lines = [parts[0][1]]
    for k, (piece, line) in enumerate(parts):
        after = parts[k + 1][1] if k + 1 < len(parts) else line
        for match in re.finditer("\n", piece):
            lines.append(after if match.end() == len(piece) else line)
    return lines


def _cell_sources(text: str) -> dict[int, list[tuple[str, int]]]:
    """For each cell index, its source strings and the file line each starts on.

    `text` is already known to be valid JSON, so the walk below never meets an error."""
    breaks = [m.start() for m in re.finditer("\n", text)]

    def line_of(offset: int) -> int:
        return bisect_right(breaks, offset - 1) + 1

    found: dict[int, list[tuple[str, int]]] = {}
    start = _skip(text, 0)
    for key, value in _members(text, start):
        if key != "cells" or text[value] != "[":
            continue
        found = {}
        for index, cell in enumerate(_items(text, value)):
            if text[cell] != "{":
                continue
            for name, source in _members(text, cell):
                if name != "source":
                    continue
                if text[source] == '"':
                    pieces = [source]
                elif text[source] == "[":
                    pieces = [item for item in _items(text, source) if text[item] == '"']
                else:
                    pieces = []
                found[index] = [(_string(text, offset), line_of(offset)) for offset in pieces]
    return found


def _string(text: str, offset: int) -> str:
    """The JSON string at `offset`, with its line breaks made LF."""
    return scanstring(text, offset + 1)[0].replace("\r\n", "\n").replace("\r", "\n")


def _skip(text: str, i: int) -> int:
    return _WS.match(text, i).end()


def _end(text: str, i: int) -> int:
    """Where the JSON value that starts at `i` ends."""
    return _DECODER.raw_decode(text, i)[1]


def _members(text: str, i: int):
    """(key, offset of the value) for each member of the object that starts at `i`."""
    i = _skip(text, i + 1)
    while text[i] != "}":
        key, i = scanstring(text, i + 1)
        value = _skip(text, _skip(text, i) + 1)
        yield key, value
        i = _skip(text, _end(text, value))
        if text[i] == ",":
            i = _skip(text, i + 1)


def _items(text: str, i: int):
    """The offset of each element of the array that starts at `i`."""
    i = _skip(text, i + 1)
    while text[i] != "]":
        yield i
        i = _skip(text, _end(text, i))
        if text[i] == ",":
            i = _skip(text, i + 1)
