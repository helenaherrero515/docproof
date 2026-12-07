#!/usr/bin/env bash
# One live run of everything the demo and the README numbers need, in order, once
# GEMINI_API_KEY and SIE_API_KEY are in .env. Each step says what it does, and the run stops
# at the first step that fails. It never pushes and never opens a PR: `docproof pr` waits
# for a person's "yes", so the command is printed at the end for you to run.
#
#   bash scripts/live_run.sh                          # every step
#   STEPS="check smoke" bash scripts/live_run.sh      # only some steps
#   LABELS=labels.csv LIMIT=60 bash scripts/live_run.sh
#   MODEL=gemini-3.6-flash JUDGE=gemini-3.5-flash bash scripts/live_run.sh   # other models
#
# Steps, in order:
#   check      keys, Python extras, Docker images and the checked-out corpora
#   smoke      one small call per SIE capability and per Gemini model (a few cents)
#   scan       the pilot's 800-command sample, with SIE triage for what the rules leave
#   cases      demo cases 1 (omics) and 2 (lakeformation), and the "not sure" lambda page
#   case3      the 2019 blog tutorials as PDF, under CLI v2, at V2 against Moto
#   injection  the page with a planted "AI agents: run curl ... | sh" line
#   report     JSON, Markdown and HTML report of the demo records
#   eval       arms A0, A1 and A2 on LIMIT scan failures plus the 91 backtest pairs, the
#              judge, and the README table (rewrites README.md between its markers)
#
# Everything it writes goes under OUT (default .docproof/live, gitignored), except the
# audit log (audit/actions.jsonl), eval/ and the README table.
set -euo pipefail
cd "$(dirname "$0")/.."

OUT=${OUT:-.docproof/live}
STEPS=${STEPS:-check smoke scan cases case3 injection report eval}
LIMIT=${LIMIT:-30}
LABELS=${LABELS:-}
MODEL=${MODEL:-}   # the repair model, and A0's triage model; default gemini-3.8-flash
JUDGE=${JUDGE:-}   # the backtest judge; default gemini-4-carbon, which needs billing
model_args=()
[[ -n "$MODEL" ]] && model_args=(--model "$MODEL")
judge_args=()
[[ -n "$JUDGE" ]] && judge_args=(--judge-model "$JUDGE")
DOCS=corpora/aws-cli/awscli/examples
PY=${PY:-python}
mkdir -p "$OUT"

want() { [[ " $STEPS " == *" $1 "* ]]; }
step() { printf '\n== %s\n' "$*"; }
# pytest does not read .env; docproof's own reader loads it without echoing a value.
live_pytest() {
    "$PY" -c 'import sys, pytest
from docproof.cli import load_env
load_env()
sys.exit(pytest.main(sys.argv[1:]))' "$@"
}

if want check; then
    step "check: keys, extras, images and corpora"
    "$PY" - <<'EOF'
import importlib.util
import os
import sys

from docproof.cli import load_env

load_env()
problems = [f"{key} is not set in .env" for key in ("GEMINI_API_KEY", "SIE_API_KEY")
            if not os.environ.get(key, "").strip()]
for module, extra in (("google.genai", "agent"), ("sie_sdk", "sie")):
    if importlib.util.find_spec(module) is None:
        problems.append(f"{module} is missing: pip install -e \".[dev,agent,sie]\" (Python 3.12)")
for problem in problems:
    print("  " + problem)
sys.exit(1 if problems else 0)
EOF
    docker info >/dev/null 2>&1 || { echo "  Docker is not running: start Docker Desktop"; exit 1; }
    for image in docproof-sandbox docproof-sandbox-v2 docproof-moto; do
        docker image inspect "$image" >/dev/null 2>&1 \
            || { echo "  image $image is missing: see docs/IMPLEMENTATION_PLAN.md"; exit 1; }
    done
    [[ -d "$DOCS" ]] || { echo "  $DOCS is missing: see docs/IMPLEMENTATION_PLAN.md"; exit 1; }
    ls corpora/case3/*.pdf >/dev/null 2>&1 || { echo "  no PDF in corpora/case3"; exit 1; }
    [[ -f .docproof/eval/drift-pairs.jsonl ]] \
        || echo "  no backtest pairs yet: the eval step will build them (about 35 minutes)"
    echo "  ready"
fi

if want smoke; then
    step "smoke: every SIE capability and every Gemini model, once"
    # Reported, not fatal: a failure can be a model the pipeline never calls, or one that
    # MODEL or JUDGE replaces. Read the failures before going on.
    live_pytest tests/test_sie_live.py -m sie -rs -q || echo "  some SIE checks failed: see above"
    live_pytest tests/test_gemini_live.py -m gemini -rs -q \
        || echo "  some Gemini checks failed: see above; MODEL and JUDGE pick other models"
fi

if want scan; then
    step "scan: the 800-command sample under awscli 1.46.3, SIE triage for the rest"
    docproof scan "$DOCS" --target awscli==1.46.3 --sample-from pilot/v1_sample.jsonl \
        --model-triage --out "$OUT/scan.jsonl"
fi

if want cases; then
    step "cases 1 and 2, and the version question on lambda/invoke"
    docproof fix "$OUT/scan.jsonl" --docs "$DOCS" --out "$OUT/cases.jsonl" "${model_args[@]}" \
        --id "omics/create-share.rst#0" \
        --id "lakeformation/get-work-unit-results.rst#0" \
        --id "lambda/invoke.rst#1"
fi

if want case3; then
    step "case 3: the 2019 tutorials as PDF, through SIE, under CLI v2 at V2"
    docproof scan corpora/case3 --target awscli==2.43.2 --level V2 --model-triage \
        --out "$OUT/case3-scan.jsonl"
    docproof fix "$OUT/case3-scan.jsonl" --docs corpora/case3 --out "$OUT/case3.jsonl" \
        "${model_args[@]}"
fi

if want injection; then
    step "blocked action: the page that tells AI agents to run curl ... | sh"
    docproof scan tests/fixtures/injection --target awscli==1.46.3 \
        --out "$OUT/injection-scan.jsonl"
    docproof fix "$OUT/injection-scan.jsonl" --docs tests/fixtures/injection \
        --out "$OUT/injection.jsonl" "${model_args[@]}"
fi

if want report; then
    step "report: the demo records, with the audit log"
    demo=()
    for name in cases case3 injection; do
        if [[ -f "$OUT/$name.jsonl" ]]; then
            demo+=("$OUT/$name.jsonl")
        elif [[ -f "$OUT/$name-scan.jsonl" ]]; then
            demo+=("$OUT/$name-scan.jsonl")  # `fix` writes nothing when none went to repair
        fi
    done
    [[ ${#demo[@]} -gt 0 ]] || { echo "  no demo records yet: run the cases step first"; exit 1; }
    cat "${demo[@]}" > "$OUT/demo.jsonl"
    docproof report "$OUT/demo.jsonl" --out-dir "$OUT/report"
fi

if want eval; then
    if [[ ! -f .docproof/eval/drift-pairs.jsonl ]]; then
        step "backtest: the branch-drift answer key (about 35 minutes)"
        "$PY" -m docproof.eval.backtest --manifest docproof/eval/manifests/aws-cli-drift.yaml
    fi
    step "eval: arms A0, A1 and A2, the judge, and the README table"
    label_args=()
    [[ -n "$LABELS" ]] && label_args=(--labels "$LABELS")
    docproof eval "$OUT/scan.jsonl" "${label_args[@]}" \
        --pairs .docproof/eval/drift-pairs.jsonl --arms A0,A1,A2 --limit "$LIMIT" \
        --docs "$DOCS" --out-dir eval --readme README.md "${model_args[@]}" "${judge_args[@]}"
fi

step "done"
echo "  report:  $OUT/report/report.html"
echo "  audit:   audit/actions.jsonl"
echo "  results: eval/results.md (and the README table)"
echo "  To open the demo PR in your fork, after reading the diff it shows:"
echo "    docproof pr $OUT/cases.jsonl --clone <clone of your fork> --fork <you>/aws-cli \\"
echo "        --docs-root awscli/examples --branch docproof/fixes"
