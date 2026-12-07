"""Smoke test against the live Gemini API. Skipped unless GEMINI_API_KEY is set and the
`agent` extra is installed.

    pytest tests/test_gemini_live.py -m gemini -rs -v

It answers what no fake can: are the three model ids in docproof/agent/gemini.py served to
this key, and does each answer in the shape DocProof expects. It has never run against the
real API: there was no key when it was written.

- ``test_model_is_served`` checks each id against the API's own model list (a free
  metadata read) and fails with the id and its constant.
- ``test_the_repair_model_answers_with_one_of_the_four_tools`` sends the repair request
  exactly as a session does (the system prompt, the four declarations, mode ANY) with the
  omics bug card, and checks that the turn is a call to one of the four names.
- ``test_the_triage_and_judge_models_answer_with_their_json`` sends one triage card to
  the A1 model and one equivalence case to the judge, and checks the answers parse.
- Every call's tokens are counted and priced; a model missing from the price table fails.

Four small calls, a few tenths of a cent in all. What is sent: one public AWS CLI example
(`aws omics create-share`), its error, two service-model descriptions and the prompts.
"""

import asyncio
from types import SimpleNamespace

import pytest

from docproof.agent import gemini
from docproof.agent.repair import _user, bug_card, build_config
from docproof.agent.tools import TOOLS
from docproof.eval import ablate, judge

pytestmark = [
    pytest.mark.gemini,
    pytest.mark.skipif(not gemini.api_key(), reason="GEMINI_API_KEY is not set"),
]
genai = pytest.importorskip("google.genai", reason="the `agent` extra is not installed")

MODELS = ("REPAIR_MODEL", "TRIAGE_MODEL", "JUDGE_MODEL")
CODE = 'aws omics create-share --resource-arn "arn:aws:omics:us-west-2:555555555555:runGroup/1234567" --principal-subscriber "123456789012" --name "my_Share-123"'  # noqa: E501
ERROR = "Unknown options: --name, my_Share-123"
RECORD = {
    "id": "omics/create-share.rst#0",
    "target": "awscli==1.46.3",
    "code": CODE,
    "run": {"level": "V1", "outcome": "rejected_unknown_option", "error": ERROR},
    "triage": {"class": "doc_bug"},
}
EVIDENCE = [
    "omics create-share (CreateShare) input: resourceArn (string, required), "
    "principalSubscriber (string, required), shareName (string). CLI options: "
    "--resource-arn, --principal-subscriber, --share-name."
]


def call(model: str, contents: list, config: dict) -> tuple[gemini.Reply, gemini.Usage]:
    usage = gemini.Usage()

    async def go():
        api = gemini.client()
        try:
            return await gemini.generate(
                api, model=model, contents=contents, config=config, usage=usage
            )
        finally:
            await gemini.close(api)

    return asyncio.run(go()), usage


def priced(usage: gemini.Usage, model: str) -> None:
    cost = usage.cost(model)
    print(f"{model}: {cost}")
    assert cost["turns"] == 1 and cost["input_tokens"] > 0
    assert cost["usd"] is not None, f"{model} is not in gemini.PRICES"


@pytest.fixture(scope="module")
def served() -> set[str]:
    api = gemini.client()
    return {gemini.model_id(model.name) for model in api.models.list()}


@pytest.mark.parametrize("constant", MODELS)
def test_model_is_served(served, constant):
    model = getattr(gemini, constant)
    assert gemini.model_id(model) in served, (
        f"gemini.{constant} = {model!r} is not served to this key; pick another in "
        f"docproof/agent/gemini.py and docs/DECISIONS.md D-50"
    )


def test_the_repair_model_answers_with_one_of_the_four_tools():
    card = bug_card(RECORD, "Creates a share for a run group.", EVIDENCE)
    config = build_config(SimpleNamespace(max_attempts=3))
    reply, usage = call(gemini.REPAIR_MODEL, [_user(card)], config)
    assert reply.calls, f"no function call; stop: {reply.stop}, text: {reply.text!r}"
    assert {c.name for c in reply.calls} <= set(TOOLS)
    print([(c.name, c.args) for c in reply.calls])
    priced(usage, gemini.REPAIR_MODEL)


def test_the_triage_and_judge_models_answer_with_their_json():
    card = ablate.triage_card(RECORD, EVIDENCE[0])
    contents = [{"role": "user", "parts": [{"text": card}]}]
    reply, usage = call(gemini.TRIAGE_MODEL, contents, ablate.triage_config())
    section = ablate.read_triage(reply.text, gemini.TRIAGE_MODEL)
    assert section is not None, f"not the triage JSON: {reply.text!r}"
    print(section)
    priced(usage, gemini.TRIAGE_MODEL)

    case = {
        "id": RECORD["id"],
        "target": RECORD["target"],
        "broken": CODE,
        "error": ERROR,
        "answer": CODE.replace('--name "my_Share-123"', '--share-name "my_Share-123"'),
        "fix": CODE.replace('--name "my_Share-123"', '--share-name "my-share"'),
    }
    contents = [{"role": "user", "parts": [{"text": judge.card(case)}]}]
    reply, usage = call(gemini.JUDGE_MODEL, contents, judge.config())
    agreed, reason = judge.read_verdict(reply.text)
    assert reason not in ("the judge's answer was not JSON", "the judge's answer had no verdict")
    print(agreed, reason)
    priced(usage, gemini.JUDGE_MODEL)
