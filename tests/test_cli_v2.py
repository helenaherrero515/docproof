"""AWS CLI v2 as a second target: the `docproof-sandbox-v2` image, what its CLI says at V1
next to CLI v1, and what its service models hold.

Every test here is marked `docker` and skips when Docker or either sandbox image is not
available. CI has no `docproof-sandbox-v2` image; build it with
`docker build -f docker/sandbox-v2.Dockerfile -t docproof-sandbox-v2 .`"""

import pytest

from docproof import sandbox
from docproof.retrieve.sources import aws
from docproof.sandbox import runner
from docproof.triage import rules

pytestmark = pytest.mark.docker

V2_VERSION = "2.43.2"
CONFIGS = {
    "v1": runner.SandboxConfig(timeout_seconds=60),
    "v2": runner.SandboxConfig(image="docproof-sandbox-v2", timeout_seconds=60),
}
OMICS = (
    "aws omics create-share --resource-arn "
    "arn:aws:omics:us-west-2:555555555555:variantStore/omics_dev_var_store "
    "--principal-subscriber 123456789012 --name my_Share-123"
)
KMS = (
    "aws kms update-custom-key-store --custom-key-store-id cks-1234567890abcdef0 "
    "--xks-proxy-uri-endpoint https://myproxy.xks.example.com"
)
INVOKE = "aws lambda invoke --function-name fmriprep-lambda-xqq"
PAYLOAD = """--payload '{"test": "test"}' out"""
# command -> (outcome under CLI v1, outcome under CLI v2, text in the v2 error)
COMMANDS = {
    "aws s3api list-buckets": (
        "accepted_by_cli",
        "accepted_by_cli",
        'aws: [ERROR]: Could not connect to the endpoint URL: "http://127.0.0.1:9/"',
    ),
    OMICS: (
        "rejected_unknown_option",
        "rejected_unknown_option",
        "aws: [ERROR]: Unknown options: --name, my_Share-123",
    ),
    # Demo case 3. Removed in v2:
    "aws ecr get-login --region us-west-2 --no-include-email": (
        "accepted_by_cli",
        "rejected_unknown_command",
        "(ParamValidation): argument operation: Found invalid choice 'get-login'",
    ),
    # v2 reads a blob argument as base64 unless told otherwise, but 2.43.2 does not refuse
    # this raw JSON: it accepts the argument and sends other bytes. So the breakage the plan
    # named for case 3 is not visible at V1 (D-41 in docs/DECISIONS.md).
    f"{INVOKE} {PAYLOAD}": (
        "accepted_by_cli",
        "accepted_by_cli",
        "Could not connect to the endpoint URL",
    ),
    # The v2 spelling of the same call, which is what `lambda/invoke.rst` documents.
    f"{INVOKE} --cli-binary-format raw-in-base64-out {PAYLOAD}": (
        "rejected_unknown_option",
        "accepted_by_cli",
        "Could not connect to the endpoint URL",
    ),
    "aws s3 cp --recursive ./hcp_example_bids s3://fmriprep-input-xqq/": (
        "needs_local_file",
        "needs_local_file",
        "aws: [ERROR]: The user-provided path ./hcp_example_bids does not exist.",
    ),
    # CLI v1 fetches a value that starts with https://; v2 passes it on as text.
    KMS: ("rejected_url_param_fetch", "accepted_by_cli", "Could not connect to the endpoint URL"),
}


@pytest.fixture(scope="module")
def images_problem():
    for config in CONFIGS.values():
        try:
            runner.check_ready(config)
        except runner.SandboxError as exc:
            return str(exc)
    return None


@pytest.fixture(autouse=True)
def _skip_without_both_images(images_problem):
    if images_problem:
        pytest.skip(images_problem)


@pytest.fixture(scope="module")
def runs(images_problem):
    """Every command of COMMANDS run at V1 in both images: (version, command) -> run section."""
    # Module scope is set up before the function-scoped skip above, so it must skip itself.
    if images_problem:
        pytest.skip(images_problem)
    found = {}
    for version, config in CONFIGS.items():
        target = "awscli==" + (V2_VERSION if version == "v2" else "1.46.3")
        records = [
            {"kind": "command", "language": "bash", "code": code, "target": target}
            for code in COMMANDS
        ]
        sandbox.run_v1(records, config, workers=2)
        found.update({(version, record["code"]): record["run"] for record in records})
    return found


@pytest.fixture(scope="module")
def v2_models(tmp_path_factory, images_problem):
    if images_problem:
        pytest.skip(images_problem)
    dest = tmp_path_factory.mktemp("models") / f"awscli=={V2_VERSION}"
    return aws.ServiceModels(aws.export_models(CONFIGS["v2"].image, dest))


def test_the_v2_image_runs_the_pinned_cli_in_the_locked_down_sandbox():
    result = runner.run_argv(["aws", "--version"], CONFIGS["v2"])
    assert result.returncode == 0 and not result.timed_out
    assert result.stdout.startswith(f"aws-cli/{V2_VERSION} ")
    # Same user and working directory as the v1 image; the root filesystem is read-only.
    result = runner.run_argv(["sh", "-c", "id -un; pwd; touch /usr/local/x"], CONFIGS["v2"])
    assert result.stdout.split() == ["runner", "/work"]
    assert "Read-only file system" in result.stderr


@pytest.mark.parametrize("code", COMMANDS)
def test_v1_outcomes_under_cli_v1_and_cli_v2(runs, code):
    v1_outcome, v2_outcome, v2_text = COMMANDS[code]
    assert runs["v1", code]["outcome"] == v1_outcome, runs["v1", code]["error"]
    assert runs["v2", code]["outcome"] == v2_outcome, runs["v2", code]["error"]
    assert v2_text in runs["v2", code]["error"]
    assert "aws: [ERROR]:" not in runs["v1", code]["error"]


def test_the_v2_export_is_read_as_cli_v2(v2_models):
    assert v2_models.cli.major == 2
    assert {"--cli-binary-format", "--no-cli-pager"} <= v2_models.cli.top_level
    assert "--v2-debug" not in v2_models.cli.top_level
    services = set(v2_models.services())
    assert len(services) > 440 and {"s3api", "configservice", "deploy", "omics"} <= services
    invoke = v2_models.operation("lambda", "invoke")
    assert invoke.positional == ("outfile",)
    assert aws.match_option(invoke, "--cli-binary-format") == "--cli-binary-format"
    assert aws.match_option(invoke, "--cli-input-yaml") is None
    assert aws.match_option(v2_models.operation("lambda", "list-functions"), "--cli-input-yaml")
    # Every operation the v2 table names exists in the v2 models.
    for service, changes in aws._by_operation(aws._CUSTOM_TABLE_V2).items():
        assert service in services, service
        for name, change in changes.items():
            if change:
                assert v2_models.operation(service, name) is not None, (service, name)


def test_the_v2_models_agree_with_what_the_v2_cli_said(v2_models, runs):
    # An unmodeled option is flagged only where the CLI reported unknown options too: the
    # model raises no alarm on a command CLI v2 accepted.
    for code, (_v1, v2_outcome, _text) in COMMANDS.items():
        argv = sandbox.levels.plan_v1({"code": code, "language": "bash"})[0]
        found = aws.inspect_command(v2_models, argv)
        if found["status"] == "ok":
            assert bool(found["unknown_options"]) == (v2_outcome == "rejected_unknown_option"), code
    get_login = aws.inspect_command(v2_models, ["aws", "ecr", "get-login", "--no-include-email"])
    assert get_login["status"] == "unknown_operation"
    assert v2_models.is_custom_command("ecr", "get-login-password")


def test_triage_under_cli_v2_needs_the_run_and_the_model_to_agree(v2_models, runs):
    def lookup(argv):
        return aws.inspect_command(v2_models, argv)

    def record(code):
        return {"code": code, "run": runs["v2", code]}

    assert rules.classify(record(OMICS), lookup)["rule"] == "option_not_in_model"
    for code, (_v1, v2_outcome, _text) in COMMANDS.items():
        if v2_outcome != "rejected_unknown_option":
            triage = rules.classify(record(code), lookup)
            assert triage is None or triage["class"] != "doc_bug", code
    # A model that is wrong about an accepted command changes nothing: the run passed.
    accepted = record("aws s3api list-buckets")
    assert rules.classify(accepted, lambda argv: {"status": "ok", "unknown_options": ["--x"]}) is (
        None
    )
