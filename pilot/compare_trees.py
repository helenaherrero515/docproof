"""Compare two aws-cli example trees (e.g. v1 vs v2, or old vs new).

Usage: python3 -I compare_trees.py <old_examples_dir> <new_examples_dir> [label_old] [label_new]

Prints counts of files, command blocks, and how the common files differ:
command lines changed, output-only changes, prose-only changes.
"""
import os
import re
import sys
from collections import Counter

CMD_START = re.compile(r"^\s{2,}aws\s+\S+")


def rst_files(root):
    out = {}
    for d, _, files in os.walk(root):
        for f in files:
            if f.endswith(".rst"):
                p = os.path.join(d, f)
                out[os.path.relpath(p, root)] = p
    return out


def parse(path):
    """Split an example file into command blocks, output blocks and prose.

    A literal block starts after a line ending in '::' and contains indented lines.
    A block whose first non-empty line starts with 'aws ' is a command block;
    blocks after a line like 'Output::' are output blocks.
    """
    with open(path, encoding="utf-8", errors="replace") as fh:
        lines = fh.read().splitlines()
    commands, outputs, prose = [], [], []
    i = 0
    while i < len(lines):
        line = lines[i]
        if line.rstrip().endswith("::"):
            is_output = line.strip().lower().startswith("output")
            text_part = line.rstrip()[:-2].strip()
            if text_part and not is_output:
                prose.append(text_part)
            j = i + 1
            block = []
            while j < len(lines) and (lines[j].strip() == "" or lines[j].startswith(" ") or lines[j].startswith("\t")):
                block.append(lines[j])
                j += 1
            body = "\n".join(b.rstrip() for b in block).strip("\n")
            first = next((b.strip() for b in block if b.strip()), "")
            if first.startswith("aws ") and not is_output:
                commands.append(normalize_cmd(body))
            elif body:
                outputs.append(body)
            i = j
        else:
            if line.strip():
                prose.append(line.strip())
            i += 1
    return commands, outputs, prose


def normalize_cmd(body):
    joined = re.sub(r"\\\s*\n\s*", " ", body)
    return re.sub(r"\s+", " ", joined).strip()


def main():
    old_root, new_root = sys.argv[1], sys.argv[2]
    lo = sys.argv[3] if len(sys.argv) > 3 else "old"
    ln = sys.argv[4] if len(sys.argv) > 4 else "new"
    old, new = rst_files(old_root), rst_files(new_root)
    common = sorted(set(old) & set(new))
    print(f"files {lo}={len(old)} {ln}={len(new)} common={len(common)} only_{lo}={len(set(old)-set(new))} only_{ln}={len(set(new)-set(old))}")

    n_cmd_old = 0
    for p in old.values():
        n_cmd_old += len(parse(p)[0])
    n_cmd_new = 0
    for p in new.values():
        n_cmd_new += len(parse(p)[0])
    print(f"command blocks {lo}={n_cmd_old} {ln}={n_cmd_new}")

    kinds = Counter()
    changed_cmd_files = []
    for rel in common:
        a, b = old[rel], new[rel]
        with open(a, encoding="utf-8", errors="replace") as fa, open(b, encoding="utf-8", errors="replace") as fb:
            if fa.read() == fb.read():
                kinds["identical"] += 1
                continue
        ca, oa, pa = parse(a)
        cb, ob, pb = parse(b)
        if ca != cb:
            kinds["command_changed"] += 1
            changed_cmd_files.append(rel)
        elif oa != ob:
            kinds["output_only"] += 1
        else:
            kinds["prose_or_format_only"] += 1
    print("common files by change kind:", dict(kinds))
    out = os.environ.get("CHANGED_LIST")
    if out:
        with open(out, "w") as fh:
            fh.write("\n".join(changed_cmd_files))


if __name__ == "__main__":
    main()
