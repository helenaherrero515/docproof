"""Classify command changes between two aws-cli example trees.

Usage: python3 -I classify_cmd_changes.py <old_examples_dir> <new_examples_dir> <changed_list_file>

For each file whose command blocks differ, canonicalize each command
(service, operation, positional args, and sorted --option value pairs)
and report whether the change is a pure reordering, or which flags were
added or removed.
"""
import os
import re
import shlex
import sys
from collections import Counter

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compare_trees import parse  # noqa: E402


def canon(cmd):
    try:
        toks = shlex.split(cmd, posix=True)
    except ValueError:
        toks = cmd.split()
    if len(toks) < 3 or toks[0] != "aws":
        return ("raw", cmd)
    # Cut at the first shell operator so pipelines don't confuse us.
    cut = []
    for t in toks:
        if t in ("|", "&&", ";", ">", ">>"):
            break
        cut.append(t)
    toks = cut
    service, op = toks[1], toks[2] if len(toks) > 2 else ""
    rest = toks[3:]
    flags, positional = [], []
    i = 0
    while i < len(rest):
        t = rest[i]
        if t.startswith("--"):
            if i + 1 < len(rest) and not rest[i + 1].startswith("--"):
                flags.append((t, rest[i + 1]))
                i += 2
            else:
                flags.append((t, None))
                i += 1
        else:
            positional.append(t)
            i += 1
    return (service, op, tuple(sorted(positional)), tuple(sorted(flags, key=lambda x: (x[0], str(x[1])))))


def flagnames(c):
    if c[0] == "raw":
        return set()
    return {f for f, _ in c[3]}


def main():
    old_root, new_root, changed_list = sys.argv[1], sys.argv[2], sys.argv[3]
    with open(changed_list) as fh:
        files = [l.strip() for l in fh if l.strip()]
    kinds = Counter()
    added, removed = Counter(), Counter()
    count_change = Counter()
    examples = {}
    for rel in files:
        ca = parse(os.path.join(old_root, rel))[0]
        cb = parse(os.path.join(new_root, rel))[0]
        sa = sorted(canon(c) for c in ca)
        sb = sorted(canon(c) for c in cb)
        if len(ca) != len(cb):
            count_change["blocks_added_or_removed"] += 1
        if sa == sb:
            kinds["reordered_or_reformatted_only"] += 1
            continue
        # Pair commands by (service, op) to see flag-level changes.
        fa = Counter()
        fb = Counter()
        for c in sa:
            for f in flagnames(c):
                fa[f] += 1
        for c in sb:
            for f in flagnames(c):
                fb[f] += 1
        add = set(fb) - set(fa)
        rem = set(fa) - set(fb)
        if not add and not rem:
            kinds["same_flags_values_changed"] += 1
        else:
            kinds["flags_added_or_removed"] += 1
            for f in add:
                added[f] += 1
                examples.setdefault(("+", f), rel)
            for f in rem:
                removed[f] += 1
                examples.setdefault(("-", f), rel)
    print("command-changed files:", len(files))
    print("by kind:", dict(kinds))
    print("files where number of command blocks differs:", count_change["blocks_added_or_removed"])
    print("top flags added (new side):", added.most_common(15))
    print("top flags removed (old side):", removed.most_common(15))
    for key in [("+", f) for f, _ in added.most_common(5)] + [("-", f) for f, _ in removed.most_common(5)]:
        print("example", key, examples.get(key))


if __name__ == "__main__":
    main()
