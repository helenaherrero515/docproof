"""Branch-drift backtest.

The aws-cli repo keeps its examples twice, on the v1 and the v2 branch, and the two copies
drift apart. Where the same example differs between the branches and only one side gets
past its own CLI at V1, the passing side is a fix a maintainer made and the failing side is
the broken doc. Those pairs are the answer key the repair agent is scored against
(docs/EVALUATION.md, "Ground truth" and "The harness" step 3).

Four steps:

1. `drift` pairs up the commands of the example files both trees have and keeps the pairs
   whose canonical command differs. Nothing runs. That is every such pair, which is more
   than the files that differ in which options they use (docs/EVALUATION.md): many fixes
   the maintainers made change only quoting, a value or a line continuation.
2. `build` runs both sides at V1, each under its own CLI, and keeps the pairs where exactly
   one side passes and the CLI turned the other down. A side that was skipped, timed out or
   stopped at a local file the sandbox does not have says nothing about its doc, so its pair
   is dropped.
3. `build` then runs each passing side under the broken side's CLI, because that is the CLI
   the agent is asked to fix the doc for. A pair whose answer does not pass there is kept and
   marked (`answer_portable` false), and `score_all` leaves it out.
4. `score` compares a fix with the answer: same canonical command, else same request, else
   a judge the caller passes in.

The request test cannot fire today. No run records a request: the run sections of
`docproof.sandbox` hold the level, outcome, error, return code and duration, V1 does not pass
`--debug`, and so neither a pair's answer nor a fix has a `request`. Agreement therefore
rests on the canonical command and the judge until a runner records one.

Nothing here executes a command: `build` takes its runners as arguments, and
`sandbox_runner` makes one from `docproof.sandbox`. The pairs hold other people's snippet
text, so they are written under `.docproof/` and never committed; the repo keeps only the
manifest with ids and counts (`manifests/aws-cli-drift.yaml`).

Run it with `python -m docproof.eval.backtest`."""

import argparse
import json
import random
import subprocess
import sys
import time
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import yaml

from docproof import sandbox
from docproof.extract import shell
from docproof.ingest import rst
from docproof.sandbox import runner
from docproof.triage import rules

MANIFESTS = Path(__file__).resolve().parent / "manifests"
# Pins both sides: repo, commits, CLI versions and the v2 image.
CORPUS_MANIFEST = MANIFESTS / "aws-cli-v1.yaml"
DRIFT_MANIFEST = MANIFESTS / "aws-cli-drift.yaml"
PAIRS_FILE = Path(".docproof/eval/drift-pairs.jsonl")
TREES_DIR = Path(".docproof/eval/trees")
CLONE = Path("corpora/aws-cli")

PASSED = ("accepted_by_cli", "exit_zero_no_network")
# Outcomes that are no verdict on the doc: the command was not run, its run did not end, or
# it stopped at a local file that only the sandbox lacks.
NO_VERDICT = ("sandbox_error", "timeout", "needs_local_file")
# Two commands that changed between the trees are taken as the same example only when at
# least this share of their words is common to both. Under it they are left unpaired: a
# pair of unrelated commands would put a wrong answer in the key.
MIN_SIMILARITY = 0.5

# Commands in, one V1 `run` section per command out, in the same order.
Runner = Callable[[list[str]], list[dict]]
# The third equivalence test. It gets {"id", "target", "broken", "error", "answer", "fix"}
# and says whether the fix does what the answer does; None when it cannot tell.
Judge = Callable[[dict], bool | None]


# --- canonical command ----------------------------------------------------------------------


def canon(code: str) -> tuple | None:
    """The canonical form of an AWS CLI command: (service, operation, positional arguments,
    sorted options). None when the block has no such form: a shell would have to expand or
    sequence it (a second `aws` command on a later line included), its quotes do not close,
    or it is not `aws <service> <operation>`. Like the pilot, only the first command of a
    pipeline counts and redirects are left out.

    Port of `canon()` in pilot/classify_cmd_changes.py on top of `shell.parse`. Where it
    differs from the pilot, and why:

    - An option owns every word up to the next option, so `--ids a b` is one option with
      two values. The pilot gave an option one value and called the rest positional.
    - Positional arguments keep their order. The pilot sorted them, which made
      `aws s3 cp a b` and `aws s3 cp b a` the same command.
    - `--name=value` is the same as `--name value`.
    - A value that is a JSON document is compared as JSON, so spacing and key order inside
      it do not count.
    - A block the shell parser skips has no canonical form. The pilot fell back to the raw
      text, and cut pipelines with a split that also cut inside quotes.

    Known limits, each of which costs a missed match and never makes a false one:

    - A top-level option written before the service (`aws --region x ec2 ...`) is read as
      the service, so such a command only equals itself written the same way.
    - A positional argument written after an option (`... --key k out.bin`) is read as one
      more value of that option, because which options take a value is not known here. The
      same command with the positional written first does not compare equal."""
    command = shell.parse(code)
    argv = command.argv
    if command.skip or argv is None or len(argv) < 3 or argv[0] != "aws" or _several(code):
        return None
    positional: list[str] = []
    options: list[tuple[str, list[str]]] = []
    for word in argv[3:]:
        if word.startswith("--") and len(word) > 2:
            name, equals, value = word.partition("=")
            options.append((name, [_value(value)] if equals else []))
        elif options:
            options[-1][1].append(_value(word))
        else:
            positional.append(_value(word))
    ordered = sorted((name, tuple(values)) for name, values in options)
    return (argv[1], argv[2], tuple(positional), tuple(ordered))


def _several(code: str) -> bool:
    """True when a later line starts another `aws` command: no backslash continues the line
    before it and no quote is open. `shell.parse` joins all lines, so it would read the
    second command as arguments of the first and the CLI would reject a block that a shell
    runs as written."""
    lines = shell.strip_prompt(code).split("\n")
    return any(
        lines[n].lstrip().startswith("aws ")
        and not lines[n - 1].rstrip().endswith("\\")
        and shell.parse("\n".join(lines[:n])).skip != shell.SKIP_QUOTES
        for n in range(1, len(lines))
    )


def _value(word: str) -> str:
    """The word, or its JSON written one way when it is a JSON object or array."""
    if word[:1] in ("{", "["):
        try:
            return json.dumps(json.loads(word), sort_keys=True, separators=(",", ":"))
        except (ValueError, RecursionError):
            pass
    return word


def _key(code: str, language: str = "bash") -> tuple:
    """What two blocks are compared by: the canonical command, else the normalized text."""
    form = canon(code) if language == "bash" else None
    return form if form is not None else ("raw", shell.normalize(code))


def same_request(first: str | None, second: str | None) -> bool:
    """The second equivalence test: both requests were recorded and they are the same.

    A request is the line botocore logs under `--debug` before it connects (operation and
    parameters), as text. The sandbox does not record one yet: `docproof.sandbox` writes no
    `request` into a run section, so today both arguments are None and this is False. The
    test is here so that scoring uses requests from the day a runner provides them."""
    if not isinstance(first, str) or not isinstance(second, str):
        return False
    return bool(first.strip()) and first.strip() == second.strip()


# --- step 1: find the drift -----------------------------------------------------------------


def commands(root: Path) -> dict[str, list[dict]]:
    """The command blocks of every `.rst` file under `root`, by POSIX path relative to it.

    Each command is {"index", "line", "language", "code"}; `index` is its number among the
    file's commands, the `n` in the id `<file>#<n>` that `docproof scan` gives it."""
    found: dict[str, list[dict]] = {}
    for path in sorted(Path(root).rglob("*.rst")):
        name = path.relative_to(root).as_posix()
        records = rst.parse(_read(path), name)
        found[name] = [
            {
                "index": index,
                "line": record["source"]["line"],
                "language": record["language"],
                "code": record["code"],
            }
            for index, record in enumerate(r for r in records if r["kind"] == "command")
        ]
    return found


def _read(path: Path) -> str:
    return path.read_text(encoding="utf-8", errors="replace")


def _words(code: str) -> Counter:
    return Counter(shell.normalize(shell.strip_prompt(code)).split())


def _similarity(first: Counter, second: Counter) -> float:
    """Share of the words of two commands that both have (Dice coefficient, 0 to 1)."""
    total = sum(first.values()) + sum(second.values())
    return 2 * sum((first & second).values()) / total if total else 0.0


def _match(old: list[dict], new: list[dict]) -> tuple[list[tuple[dict, dict]], int, int]:
    """Pair up the commands of one file that changed between the trees.

    Returns (pairs, old commands left over, new commands left over). A command whose
    canonical form is on both sides did not change, wherever it sits in the file, and is
    set aside first. What is left is paired by likeness, most alike first, and for equal
    likeness the commands closest in position. Commands that are not alike enough are an
    example added, removed or rewritten, not a changed one, and stay unpaired."""
    keys = [_key(command["code"], command["language"]) for command in new]
    free = set(range(len(new)))
    changed = []
    for command in old:
        key = _key(command["code"], command["language"])
        twin = next((i for i in sorted(free) if keys[i] == key), None)
        if twin is None:
            changed.append(command)
        else:
            free.discard(twin)
    words = {i: _words(new[i]["code"]) for i in free}
    candidates = []
    for position, command in enumerate(changed):
        mine = _words(command["code"])
        for i in free:
            likeness = _similarity(mine, words[i])
            if likeness >= MIN_SIMILARITY:
                distance = abs(command["index"] - new[i]["index"])
                candidates.append((-likeness, distance, position, i))
    pairs = []
    taken: set[int] = set()
    for _likeness, _distance, position, i in sorted(candidates):
        if position not in taken and i in free:
            taken.add(position)
            free.discard(i)
            pairs.append((changed[position], new[i]))
    pairs.sort(key=lambda pair: pair[0]["index"])
    return pairs, len(changed) - len(pairs), len(free)


def _runnable(command: dict) -> bool:
    return command["language"] == "bash" and canon(command["code"]) is not None


def _side(command: dict) -> dict:
    return {"index": command["index"], "line": command["line"], "code": command["code"]}


def _option_names(command: dict) -> set[str]:
    form = canon(command["code"]) if command["language"] == "bash" else None
    return {name for name, _values in form[3]} if form else set()


def drift(v1_root: Path, v2_root: Path, counts: Counter | None = None) -> list[dict]:
    """The command pairs that differ between two example trees. Runs nothing.

    Looks at the `.rst` files both trees have, pairs up their commands (`_match`) and
    keeps each pair whose canonical command differs and that V1 can run on both sides. One
    dict per pair: `id` (`<file>#<index>`), `file`, `index` (the command's number in the v1
    file) and `v1` and `v2`, each {"index", "line", "code"}.

    `counts`, when given, is filled with what was seen on the way: files in each tree and
    in both, shared files whose text differs and whose commands differ, shared files and
    kept pairs that differ in which options they use, commands in the shared files, the
    pairs kept, the pairs dropped because a side cannot run at V1 (shell features, several
    commands in one block, open quotes, a Windows block, not an `aws` call), and the changed
    commands that found no partner. A block with no canonical form shows no options, so a
    file with such a block on one side only can count as differing in its options."""
    counts = counts if counts is not None else Counter()
    old, new = commands(v1_root), commands(v2_root)
    shared = sorted(set(old) & set(new))
    counts.update(files_v1=len(old), files_v2=len(new), files_shared=len(shared))
    pairs = []
    for name in shared:
        counts["commands_v1"] += len(old[name])
        counts["commands_v2"] += len(new[name])
        if _read(Path(v1_root) / name) != _read(Path(v2_root) / name):
            counts["files_differ"] += 1
        used = [set().union(*map(_option_names, side[name])) for side in (old, new)]
        counts["files_option_names_differ"] += used[0] != used[1]
        matched, left_old, left_new = _match(old[name], new[name])
        counts["unpaired_v1"] += left_old
        counts["unpaired_v2"] += left_new
        if matched or left_old or left_new:
            counts["files_commands_differ"] += 1
        kept = 0
        for first, second in matched:
            if not (_runnable(first) and _runnable(second)):
                counts["pairs_not_runnable"] += 1
                continue
            kept += 1
            counts["pairs_option_names_differ"] += _option_names(first) != _option_names(second)
            pairs.append(
                {
                    "id": f"{name}#{first['index']}",
                    "file": name,
                    "index": first["index"],
                    "v1": _side(first),
                    "v2": _side(second),
                }
            )
        counts["pairs_differ"] += kept
        counts["files_with_pairs"] += bool(kept)
    return pairs


# --- steps 2 and 3: run both sides ----------------------------------------------------------


def load_sides(manifest: Path = CORPUS_MANIFEST) -> dict[str, dict]:
    """The two pinned sides of the backtest, read from the corpus manifest.

    {"v1": {...}, "v2": {...}}, each with `repo`, `branch`, `sha`, `docs_path`, `target`
    (for example "awscli==1.46.3") and `image`."""
    data = yaml.safe_load(Path(manifest).read_text(encoding="utf-8"))
    other = data["drift_pair"]
    common = {"repo": data["repo"], "docs_path": data["docs_path"]}
    return {
        "v1": {
            **common,
            "branch": data["branch"],
            "sha": str(data["sha"]),
            "target": f"awscli=={data['tools']['awscli']}",
            "image": data.get("image", runner.SandboxConfig.image),
        },
        "v2": {
            **common,
            "branch": other["branch"],
            "sha": str(other["sha"]),
            "target": f"awscli=={other['tools']['awscli']}",
            "image": other["image"],
        },
    }


def sandbox_runner(
    image: str,
    workers: int = 8,
    timeout: float = runner.SandboxConfig.timeout_seconds,
    on_result: Callable[[int, object], None] | None = None,
) -> Runner:
    """A `Runner` that runs each command at V1 in the sandbox image of one CLI: one fresh
    container per command, networking off, the dead endpoint appended.

    Its run sections hold no `request` (see the module docstring)."""
    config = runner.SandboxConfig(image=image, timeout_seconds=timeout)

    def run(codes: list[str]) -> list[dict]:
        records = [{"kind": "command", "language": "bash", "code": code} for code in codes]
        sandbox.run_v1(records, config, workers, on_result)
        return [record["run"] for record in records]

    return run


def _run_once(run: Runner, codes: list[str]) -> dict[str, dict]:
    """Run each distinct command once: code -> run section."""
    distinct = list(dict.fromkeys(codes))
    sections = run(distinct) if distinct else []
    if len(sections) != len(distinct):
        raise ValueError(f"the runner returned {len(sections)} runs for {len(distinct)} commands")
    return dict(zip(distinct, sections, strict=True))


def _verdict(run: dict) -> bool | None:
    """True when the command passed V1, False when the CLI turned it down, None when the
    run says nothing about the doc: skipped, never started, timed out, or a local file is
    missing (by the outcome, or by a triage rule that reads the error as `needs_fixture`)."""
    outcome = run.get("outcome") or ""
    if outcome in PASSED:
        return True
    if not outcome or outcome.startswith("skipped_") or outcome in NO_VERDICT:
        return None
    triage = rules.classify({"run": run})
    if triage and triage["class"] == "needs_fixture":
        return None
    return False


def build(
    pairs: list[dict],
    run_v1: Runner,
    run_v2: Runner,
    *,
    sides: dict[str, dict] | None = None,
    counts: Counter | None = None,
) -> list[dict]:
    """Run the pairs `drift` found and return the answer key.

    Every v1 command goes through `run_v1` and every v2 command through `run_v2`: each
    side under its own CLI. A pair is kept when exactly one side passes V1 and the CLI
    turned the other down. A side that gave no verdict (`_verdict`) drops its pair,
    whatever the other side did. Then the passing command is run under the broken side's
    CLI.

    One dict per kept pair:

    - `id`, `file`, `index`: as in `drift`.
    - `broken`: `side` ("v1" or "v2"), `target`, `repo`, `sha`, `index`, `line`, `code`,
      `outcome`, `error`, `returncode`. The doc to repair.
    - `answer`: `side`, `target`, `index`, `line`, `code`, `outcome` (under its own CLI),
      `outcome_under_broken` (under the broken side's CLI) and, when the runner recorded
      one, `request` (under the broken side's CLI, to compare with the request of a fix).
    - `answer_portable`: whether the answer passes under the broken side's CLI. When it does
      not, the maintainer's fix is no fix for that CLI and the pair is not scored.

    `sides` defaults to `load_sides()`. `counts`, when given, gets `ran`, `both_pass`,
    `both_fail`, `no_verdict` (pairs), `no_verdict_<outcome>` (the sides behind them),
    `broken_v1`, `broken_v2`, `answer_portable` and `answer_not_portable`."""
    sides = sides if sides is not None else load_sides()
    counts = counts if counts is not None else Counter()
    runners = {"v1": run_v1, "v2": run_v2}
    runs = {side: _run_once(run, [pair[side]["code"] for pair in pairs]) for side, run in
            runners.items()}  # fmt: skip
    kept = []
    for pair in pairs:
        verdicts = {side: _verdict(runs[side][pair[side]["code"]]) for side in runners}
        counts["ran"] += 1
        if None in verdicts.values():
            counts["no_verdict"] += 1
            for side, verdict in verdicts.items():
                if verdict is None:
                    outcome = runs[side][pair[side]["code"]].get("outcome") or "none"
                    counts[f"no_verdict_{outcome}"] += 1
        elif verdicts["v1"] == verdicts["v2"]:
            counts["both_pass" if verdicts["v1"] else "both_fail"] += 1
        else:
            broken, answer = ("v2", "v1") if verdicts["v1"] else ("v1", "v2")
            counts[f"broken_{broken}"] += 1
            kept.append(_answer_pair(pair, broken, answer, runs, sides))
    for side, run in runners.items():
        mine = [pair for pair in kept if pair["broken"]["side"] == side]
        ported = _run_once(run, [pair["answer"]["code"] for pair in mine])
        for pair in mine:
            section = ported[pair["answer"]["code"]]
            pair["answer"]["outcome_under_broken"] = section.get("outcome") or ""
            if isinstance(section.get("request"), str):
                pair["answer"]["request"] = section["request"]
            pair["answer_portable"] = _verdict(section) is True
            counts["answer_portable" if pair["answer_portable"] else "answer_not_portable"] += 1
    return kept


def _answer_pair(pair: dict, broken: str, answer: str, runs: dict, sides: dict) -> dict:
    failed = runs[broken][pair[broken]["code"]]
    passed = runs[answer][pair[answer]["code"]]
    return {
        "id": pair["id"],
        "file": pair["file"],
        "index": pair["index"],
        "broken": {
            "side": broken,
            "target": sides[broken]["target"],
            "repo": sides[broken]["repo"],
            "sha": sides[broken]["sha"],
            **pair[broken],
            "outcome": failed["outcome"],
            "error": failed.get("error") or "",
            "returncode": failed.get("returncode"),
        },
        "answer": {
            "side": answer,
            "target": sides[answer]["target"],
            **pair[answer],
            "outcome": passed["outcome"],
        },
        "answer_portable": False,
    }


def to_record(pair: dict) -> dict:
    """The broken side of a pair as a snippet record with its V1 `run` filled in.

    It validates against the snippet schema and carries no triage: triage decides, as for
    any scanned record, whether `docproof fix` may take it. The id is the pair's id, so a
    fix is found again by it; when the broken side is v2 and the command sits at another
    position there, `source.line` still points at it."""
    broken = pair["broken"]
    return {
        "id": pair["id"],
        "source": {
            "repo": broken["repo"],
            "sha": broken["sha"],
            "file": pair["file"],
            "line": broken["line"],
        },
        "target": broken["target"],
        "kind": "command",
        "language": "bash",
        "code": broken["code"],
        "run": {
            "level": "V1",
            "outcome": broken["outcome"],
            "error": broken["error"],
            "returncode": broken["returncode"],
        },
    }


# --- step 4: score a fix --------------------------------------------------------------------


def score(
    pair: dict,
    fix_code: str | None,
    fix_request: str | None = None,
    *,
    judge: Judge | None = None,
) -> dict:
    """Whether a fix for the broken side agrees with the maintainer's fix.

    Returns {"id", "agreed", "how"}. `agreed` is None when there is no fix to score. The
    tests are tried in order (docs/EVALUATION.md, "When two fixes count as equivalent"):

    1. "canonical": the fix and the answer have the same canonical command.
    2. "request": both have a recorded request and the two are equal (`same_request`).
    3. "judged": `judge`, when one is passed in, compared them; `agreed` is its answer,
       None when it could not tell.

    With no judge, a fix that passes neither of the first two tests does not agree:
    `agreed` False, `how` None."""
    result: dict = {"id": pair["id"], "agreed": None, "how": None}
    if fix_code is None:
        return result
    answer = pair["answer"]
    if _key(fix_code) == _key(answer["code"]):
        return {**result, "agreed": True, "how": "canonical"}
    if same_request(fix_request, answer.get("request")):
        return {**result, "agreed": True, "how": "request"}
    if judge is None:
        return {**result, "agreed": False}
    case = {
        "id": pair["id"],
        "target": pair["broken"]["target"],
        "broken": pair["broken"]["code"],
        "error": pair["broken"]["error"],
        "answer": answer["code"],
        "fix": fix_code,
    }
    return {**result, "agreed": judge(case), "how": "judged"}


def score_all(
    pairs: list[dict], fixes: dict[str, dict], *, judge: Judge | None = None
) -> list[dict]:
    """Score every pair that can be scored: one `score` row per pair whose answer is
    portable, in the order of `pairs`. A pair whose answer does not pass under the broken
    side's CLI has no row.

    `fixes` maps a pair id to the record `docproof fix` wrote for it, or to its `fix`
    section alone ({"code", "request"}). A pair with no entry, or whose record has no
    `fix`, is scored as no fix (`agreed` None)."""
    rows = []
    for pair in pairs:
        if not pair.get("answer_portable"):
            continue
        entry = fixes.get(pair["id"])
        fix = None
        if isinstance(entry, dict):
            # A whole record without a fix must not be read as a fix section: its `code`
            # is the broken command.
            fix = entry.get("fix") if "fix" in entry or "source" in entry else entry
        fix = fix if isinstance(fix, dict) else {}
        rows.append(score(pair, fix.get("code"), fix.get("request"), judge=judge))
    return rows


# --- the pairs file -------------------------------------------------------------------------


def write_pairs(pairs: list[dict], path: Path) -> None:
    """Write the pairs as JSONL: UTF-8, one pair per line, `\\n` line ends."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        for pair in pairs:
            handle.write(json.dumps(pair, ensure_ascii=False) + "\n")


def read_pairs(path: Path) -> list[dict]:
    """Read what `write_pairs` wrote. Only `\\n` ends a line: snippet text may hold other
    characters that `str.splitlines` would also split at."""
    with Path(path).open(encoding="utf-8", newline="") as handle:
        text = handle.read()
    return [json.loads(line) for line in text.split("\n") if line.strip()]


# --- the two trees --------------------------------------------------------------------------


def _git(clone: Path, *args: str, data: bytes | None = None) -> bytes:
    done = subprocess.run(
        ["git", "-C", str(clone), *args],
        input=data,
        stdin=subprocess.DEVNULL if data is None else None,
        capture_output=True,
        check=False,
    )
    if done.returncode != 0:
        message = done.stderr.decode("utf-8", errors="replace").strip()
        raise RuntimeError(f"git {args[0]} failed in {clone}: {message}")
    return done.stdout


def export_tree(clone: Path, sha: str, docs_path: str, dest: Path) -> Path:
    """Copy the `.rst` files under `docs_path` at commit `sha` into `dest`; return `dest`.

    Reads the objects of the clone and leaves its HEAD, index and working tree alone, so
    both sides come from their pinned commits whatever is checked out. In a blobless clone
    git fetches the blobs it does not have. A tree already exported is not exported again."""
    dest = Path(dest)
    commit = _git(clone, "rev-parse", "--verify", f"{sha}^{{commit}}").decode().strip()
    marker = dest / ".exported"
    if marker.is_file() and marker.read_text(encoding="utf-8").strip() == commit:
        return dest
    prefix = docs_path.strip("/") + "/"
    wanted = []
    for entry in _git(clone, "ls-tree", "-r", "-z", commit, "--", prefix).split(b"\0"):
        meta, _tab, name = entry.decode("utf-8", errors="surrogateescape").partition("\t")
        fields = meta.split()
        if len(fields) == 3 and fields[0].startswith("100") and name.endswith(".rst"):
            wanted.append((fields[2], name[len(prefix) :]))
    blobs = _git(clone, "cat-file", "--batch", data="".join(f"{o}\n" for o, _ in wanted).encode())
    root = dest.resolve()
    offset = 0
    for oid, name in wanted:
        end = blobs.index(b"\n", offset)
        header = blobs[offset:end].split()
        if len(header) != 3 or header[0].decode() != oid or header[1] != b"blob":
            raise RuntimeError(f"git has no blob {oid} for {name} at {sha}")
        size = int(header[2])
        target = (root / name).resolve()
        if not target.is_relative_to(root):
            raise RuntimeError(f"refusing to write outside {dest}: {name!r}")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(blobs[end + 1 : end + 1 + size])
        offset = end + 1 + size + 1
    marker.write_text(commit + "\n", encoding="utf-8")
    return dest


# --- the manifest and the command line ------------------------------------------------------

_MANIFEST_HEADER = """\
# Branch-drift answer key: which aws-cli examples differ between the v1 and v2 branches and
# pass V1 on one side only. Ids and counts only: the repo stores manifests, never copies of
# the docs (AGENTS.md rule 10). The pairs with their snippet text are rebuilt from the two
# pinned commits by `python -m docproof.eval.backtest` into .docproof/eval/ (gitignored).
# Written by that command; see docs/EVALUATION.md.

"""


def write_manifest(
    path: Path,
    sides: dict[str, dict],
    counts: Counter,
    pairs: list[dict],
    sample: dict | None,
) -> None:
    """Write the drift manifest: both pinned sides, the sample taken (None for a full run),
    the counts and one row per kept pair with its id, the broken side, the outcome names and
    `answer_portable`. No snippet text."""
    data = {
        "name": "aws-cli-drift",
        "repo": sides["v1"]["repo"],
        "docs_path": sides["v1"]["docs_path"],
        "level": "V1",
        "sides": {
            side: {key: pinned[key] for key in ("branch", "sha", "target", "image")}
            for side, pinned in sides.items()
        },
        "sample": sample,
        "counts": {name: counts[name] for name in sorted(counts)},
        "pairs": [
            {
                "id": pair["id"],
                "broken": pair["broken"]["side"],
                "outcome": pair["broken"]["outcome"],
                "answer_under_broken": pair["answer"]["outcome_under_broken"],
                "answer_portable": pair["answer_portable"],
            }
            for pair in pairs
        ],
    }
    text = yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=100)
    with Path(path).open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(_MANIFEST_HEADER + text)


def _progress(label: str) -> Callable[[int, object], None]:
    done = 0

    def report(_index: int, _result: object) -> None:
        nonlocal done
        done += 1
        if done % 100 == 0:
            print(f"  {label}: ran {done}", file=sys.stderr)

    return report


def summary(counts: Counter) -> str:
    """The counts of a run as the lines the command prints."""
    one = counts["broken_v1"] + counts["broken_v2"]
    lines = [
        f"example files: {counts['files_v1']} in v1, {counts['files_v2']} in v2, "
        f"{counts['files_shared']} in both",
        f"shared files whose text differs: {counts['files_differ']}",
        f"shared files whose commands differ: {counts['files_commands_differ']} "
        f"({counts['files_with_pairs']} with a pair that can run)",
        f"shared files that differ in which options they use: "
        f"{counts['files_option_names_differ']}",
        f"command pairs that differ and can run on both sides: {counts['pairs_differ']} "
        f"({counts['pairs_option_names_differ']} in which options they use)",
        f"  dropped, a side cannot run at V1: {counts['pairs_not_runnable']}",
        f"  changed commands with no partner: {counts['unpaired_v1']} in v1, "
        f"{counts['unpaired_v2']} in v2",
    ]
    if not counts["ran"]:
        return "\n".join(lines)
    reasons = ", ".join(
        f"{name.removeprefix('no_verdict_')} {count}"
        for name, count in sorted(counts.items())
        if name.startswith("no_verdict_")
    )
    lines += [
        f"pairs run at V1: {counts['ran']}",
        f"  both sides pass: {counts['both_pass']}",
        f"  both sides fail: {counts['both_fail']}",
        f"  a side gave no verdict: {counts['no_verdict']}"
        + (f" (sides: {reasons})" if reasons else ""),
        f"  exactly one side passes: {one} "
        f"(v1 broken: {counts['broken_v1']}, v2 broken: {counts['broken_v2']})",
        f"answers that pass under the broken side's CLI: {counts['answer_portable']} of {one}",
    ]
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="python -m docproof.eval.backtest",
        description="Build the branch-drift answer key from the two pinned aws-cli trees.",
    )
    parser.add_argument("--clone", type=Path, default=CLONE, help="a clone of the repo")
    parser.add_argument("--trees", type=Path, default=TREES_DIR, help="where the trees go")
    parser.add_argument("--out", type=Path, default=PAIRS_FILE, help="the pairs, one per line")
    parser.add_argument("--manifest", type=Path, help="also write the ids and counts here")
    parser.add_argument("--workers", type=int, default=8, help="containers in parallel")
    parser.add_argument(
        "--timeout", type=float, default=runner.SandboxConfig.timeout_seconds, help="per run"
    )
    parser.add_argument("--limit", type=int, help="run a random sample of this many pairs")
    parser.add_argument("--seed", type=int, default=7, help="seed for --limit (default 7)")
    parser.add_argument("--no-run", action="store_true", help="stop after counting the drift")
    args = parser.parse_args(argv)

    sides = load_sides()
    counts: Counter = Counter()
    try:
        roots = {
            side: export_tree(args.clone, pinned["sha"], pinned["docs_path"],
                              args.trees / pinned["sha"])
            for side, pinned in sides.items()
        }  # fmt: skip
    except (RuntimeError, OSError) as error:
        print(f"backtest: {error}", file=sys.stderr)
        return 1
    pairs = drift(roots["v1"], roots["v2"], counts)
    sample = None
    if args.limit is not None and args.limit < len(pairs):
        sample = {"seed": args.seed, "size": args.limit, "of": len(pairs)}
        chosen = set(random.Random(args.seed).sample(range(len(pairs)), args.limit))
        pairs = [pair for index, pair in enumerate(pairs) if index in chosen]
    if args.no_run:
        print(summary(counts))
        return 0

    runners = {}
    try:
        for side, pinned in sides.items():
            runner.check_ready(runner.SandboxConfig(image=pinned["image"]))
            runners[side] = sandbox_runner(
                pinned["image"], args.workers, args.timeout, _progress(pinned["target"])
            )
        started = time.monotonic()
        key = build(pairs, runners["v1"], runners["v2"], sides=sides, counts=counts)
    except runner.SandboxError as error:
        print(f"backtest: {error}", file=sys.stderr)
        return 1
    elapsed = time.monotonic() - started
    write_pairs(key, args.out)
    if args.manifest:
        write_manifest(args.manifest, sides, counts, key, sample)
    print(summary(counts))
    if sample:
        print(f"sample: {sample['size']} of {sample['of']} pairs, seed {sample['seed']}")
    print(f"ran both sides of {counts['ran']} pairs in {elapsed:.0f}s; wrote {len(key)} pairs "
          f"to {args.out}")  # fmt: skip
    return 0


if __name__ == "__main__":
    sys.exit(main())
