"""Step 1, ingest: turn a docs source into an inventory of code blocks (FR-1)."""

import warnings
from pathlib import Path

from docproof.ingest import markdown, notebook, pdf, rst

PARSERS = {
    ".rst": rst.parse,
    ".md": markdown.parse,
    ".mdx": markdown.parse,
    ".ipynb": notebook.parse,
}
# Read through SIE document-to-markdown, so they need a client (or a saved conversion).
CONVERTED = {".pdf"}


class IngestWarning(UserWarning):
    """A doc under the scanned root was left out of the inventory."""


def ingest_path(
    root: Path,
    sie=None,
    *,
    markdown_dir: Path = pdf.MARKDOWN_DIR,
    skipped: list[dict] | None = None,
) -> list[dict]:
    """Inventory every code block under `root`, a directory or a single doc file.

    `source.file` is the POSIX-style path relative to `root` (the file's name when
    `root` is a file). Files are read in sorted order of that path.

    A PDF is converted with `sie`, a `docproof.sie.SIE`, and its Markdown is kept under
    `markdown_dir` (see `docproof.ingest.pdf`). A PDF that cannot be converted, because
    no client was given or because SIE failed, is never dropped silently. When it is the
    root itself, `pdf.PDFError` (a `ValueError`) is raised. Inside a directory the other
    docs are still read and the PDF is reported: as a `{"file", "reason"}` row appended
    to `skipped` when the caller passes a list, as an `IngestWarning` otherwise. A
    notebook that is not valid nbformat 4 JSON (`notebook.NotebookError`) is handled the
    same way."""
    root = Path(root)
    known = set(PARSERS) | CONVERTED
    if root.is_file():
        if root.suffix.lower() not in known:
            raise ValueError(f"cannot ingest {root.name}: expected one of {sorted(known)}")
        files = {root.name: root}
    elif root.is_dir():
        files = {
            path.relative_to(root).as_posix(): path
            for path in root.rglob("*")
            if path.suffix.lower() in known
            and path.is_file()
            # Run-time output, the saved conversions among it, is not a doc.
            and ".docproof" not in path.relative_to(root).parts
        }
    else:
        raise FileNotFoundError(root)
    records = []
    for name in sorted(files):
        suffix = files[name].suffix.lower()
        try:
            if suffix in CONVERTED:
                records.extend(pdf.parse(files[name], name, sie, markdown_dir=markdown_dir))
                continue
            text = files[name].read_text(encoding="utf-8", errors="replace")
            records.extend(PARSERS[suffix](text, name))
        except (pdf.PDFError, notebook.NotebookError) as error:
            if root.is_file():
                raise
            if skipped is None:
                warnings.warn(f"skipped {name}: {error}", IngestWarning, stacklevel=2)
            else:
                skipped.append({"file": name, "reason": str(error)})
    return records
