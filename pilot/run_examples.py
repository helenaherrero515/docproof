"""Run every AWS CLI example command through client-side validation only.

Usage: python3 -I run_examples.py <examples_dir> <aws_binary> <out_jsonl> [workers] [limit]

Each command runs with --endpoint-url pointed at a closed local port, so no
request can reach AWS. If the CLI accepts the command, the only error is a
connection failure; anything else means the CLI rejected it (or a local
prerequisite such as a file is missing). Commands run as argument lists,
never through a shell, in a throwaway working directory.
"""
import json
import os
import random
import re
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ThreadPoolExecutor

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from compare_trees import parse  # noqa: E402

DEAD = "http://127.0.0.1:9"
SHELL_FEATURES = re.compile(r"\$\(|`|\$\{|\$[A-Za-z_]|<<|&&|\|\||;")


def collect(root):
    items = []
    for d, _, files in os.walk(root):
        for f in sorted(files):
            if not f.endswith(".rst"):
                continue
            p = os.path.join(d, f)
            rel = os.path.relpath(p, root)
            for i, cmd in enumerate(parse(p)[0]):
                items.append({"file": rel, "idx": i, "cmd": cmd})
    return items


def prepare(cmd):
    if SHELL_FEATURES.search(cmd):
        return None, "skipped_shell_features"
    # Keep only the aws part of a pipeline or redirect.
    for op in (" | ", " > ", " >> ", " 2>"):
        if op in cmd:
            cmd = cmd.split(op)[0]
    try:
        toks = shlex.split(cmd)
    except ValueError:
        return None, "skipped_unparseable_quotes"
    if len(toks) < 2 or toks[0] != "aws":
        return None, "skipped_not_aws"
    out = []
    skip_next = False
    for t in toks[1:]:
        if skip_next:
            skip_next = False
            continue
        if t == "--endpoint-url":
            skip_next = True
            continue
        if t.startswith("--endpoint-url="):
            continue
        out.append(t)
    return out, None


def classify(rc, err):
    e = err
    if "Could not connect to the endpoint URL" in e or "Connect timeout" in e:
        return "accepted_by_cli"
    if "Unknown options" in e:
        return "rejected_unknown_option"
    if "Invalid choice" in e or "invalid choice" in e:
        return "rejected_unknown_command"
    if "Parameter validation failed" in e:
        return "rejected_param_validation"
    if "the following arguments are required" in e:
        return "rejected_missing_required"
    if "Invalid base64" in e:
        return "rejected_binary_format"
    if "Unable to load paramfile" in e or "does not exist" in e or "No such file" in e:
        return "needs_local_file"
    if "Error parsing parameter" in e:
        return "rejected_malformed_value"
    if "expected one argument" in e or "argument" in e and "expected" in e:
        return "rejected_argument_syntax"
    if rc == 0:
        return "exit_zero_no_network"
    return "other"


def run_one(item, aws_bin, env):
    args, skip = prepare(item["cmd"])
    if skip:
        return dict(item, outcome=skip, rc=None, err="")
    with tempfile.TemporaryDirectory() as cwd:
        try:
            p = subprocess.run(
                [aws_bin] + args + ["--endpoint-url", DEAD, "--cli-connect-timeout", "1"],
                cwd=cwd, env=env, capture_output=True, text=True, timeout=20, stdin=subprocess.DEVNULL,
            )
            err = (p.stderr or "")[-600:]
            return dict(item, outcome=classify(p.returncode, err), rc=p.returncode, err=err)
        except subprocess.TimeoutExpired:
            return dict(item, outcome="timeout", rc=None, err="")


def main():
    root, aws_bin, out_path = sys.argv[1], sys.argv[2], sys.argv[3]
    workers = int(sys.argv[4]) if len(sys.argv) > 4 else 8
    limit = int(sys.argv[5]) if len(sys.argv) > 5 else 0
    items = collect(root)
    if limit and limit < len(items):
        random.Random(7).shuffle(items)
        items = items[:limit]
    env = {
        "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
        "HOME": os.environ.get("PILOT_HOME", tempfile.mkdtemp()),
        "AWS_ACCESS_KEY_ID": "AKIAEXAMPLE",
        "AWS_SECRET_ACCESS_KEY": "example",
        "AWS_DEFAULT_REGION": "us-east-1",
        "AWS_MAX_ATTEMPTS": "1",
        "AWS_PAGER": "",
        "AWS_EC2_METADATA_DISABLED": "true",
    }
    with ThreadPoolExecutor(max_workers=workers) as ex:
        results = list(ex.map(lambda it: run_one(it, aws_bin, env), items))
    with open(out_path, "w") as fh:
        for r in results:
            fh.write(json.dumps(r) + "\n")
    c = Counter(r["outcome"] for r in results)
    print("commands:", len(results))
    for k, v in c.most_common():
        print(f"  {k}: {v}")


if __name__ == "__main__":
    main()
