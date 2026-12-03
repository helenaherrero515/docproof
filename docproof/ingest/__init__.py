"""Step 1, ingest: turn a docs source into an inventory of code blocks (FR-1)."""

from pathlib import Path

from docproof.ingest import markdown, rst

PARSERS = {".rst": rst.parse, ".md": markdown.parse, ".mdx": markdown.parse}


def ingest_path(root: Path) -> list[dict]:
    """Inventory every code block under `root`, a directory or a single doc file.

    `source.file` is the POSIX-style path relative to `root` (the file's name when
    `root` is a file). Files are read in sorted order of that path."""
    root = Path(root)
    if root.is_file():
        if root.suffix.lower() not in PARSERS:
            raise ValueError(f"cannot ingest {root.name}: expected one of {sorted(PARSERS)}")
        files = {root.name: root}
    elif root.is_dir():
        files = {
            path.relative_to(root).as_posix(): path
            for path in root.rglob("*")
            if path.suffix.lower() in PARSERS and path.is_file()
        }
    else:
        raise FileNotFoundError(root)
    records = []
    for name in sorted(files):
        text = files[name].read_text(encoding="utf-8", errors="replace")
        records.extend(PARSERS[files[name].suffix.lower()](text, name))
    return records
