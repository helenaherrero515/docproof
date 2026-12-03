"""The AWS service models: what the CLI accepts and returns for each operation.

Most tests read the small synthetic models in tests/fixtures/botocore. The last part is
marked `docker`: it copies the real models out of the sandbox image and checks the cases
the pilot found. It is skipped when Docker or the image is not available.
"""

import gzip
import io
import itertools
import json
import shutil
import tarfile
from pathlib import Path

import pytest

from docproof.retrieve.sources import aws
from docproof.retrieve.sources.aws import (
    GLOBAL_OPTIONS,
    ServiceModels,
    describe,
    evidence_for,
    inspect_command,
    match_option,
    search,
    xform_name,
)
from docproof.sandbox import runner
from docproof.sandbox.runner import SandboxError
from docproof.triage import rules

FIXTURES = Path(__file__).parent / "fixtures" / "botocore"


@pytest.fixture
def models():
    return ServiceModels(FIXTURES)


# --- names ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "name, expected",
    [
        ("CreateShare", "create-share"),
        ("shareName", "share-name"),
        ("DescribeDBInstances", "describe-db-instances"),
        ("TapeARNs", "tape-arns"),
        ("SSECustomerKeyMD5", "sse-customer-key-md5"),
        ("already-dashed", "already-dashed"),
        # botocore lists these whole names as exceptions to its own rule ...
        ("CreateCachediSCSIVolume", "create-cached-iscsi-volume"),
        ("ExecutePartiQLStatement", "execute-partiql-statement"),
        ("ListHITsForQualificationType", "list-hits-for-qualification-type"),
        # ... and applies the rule to every other name that holds the same word.
        ("OAuth2Token", "o-auth2-token"),
    ],
)
def test_xform_name_follows_botocore(name, expected):
    assert xform_name(name) == expected


def test_services_are_the_directories_that_hold_a_service_model(models):
    assert models.services() == ["configservice", "widgets"]


def test_a_renamed_service_answers_to_its_cli_name_only(models):
    assert models.operations("configservice") == ["describe-rules"]
    assert models.operation("configservice", "describe-rules").service == "configservice"
    assert models.operation("config", "describe-rules") is None


def test_operations_come_from_the_newest_api_version(models):
    assert models.operations("widgets") == [
        "create-widget", "delete-widget", "get-widget-blueprint", "list-parts",
        "list-widget-arns", "list-widgets",
    ]  # fmt: skip
    assert models.operation("widgets", "retired-operation") is None


def test_unknown_service_and_operation_give_none(models):
    assert models.operation("gadgets", "create-gadget") is None
    assert models.operation("widgets", "create-gadget") is None
    assert models.operations("gadgets") == []
    assert ServiceModels(FIXTURES / "missing").services() == []


# --- options --------------------------------------------------------------------------------


def test_options_are_named_after_the_input_members(models):
    create = models.operation("widgets", "create-widget")
    assert (create.service, create.name, create.api_name) == (
        "widgets", "create-widget", "CreateWidget",
    )  # fmt: skip
    assert list(create.options) == [
        "--widget-name", "--color", "--client-token", "--dry-run", "--no-dry-run", "--weight",
        "--tags", "--dimensions", "--part-ids", "--blueprint", "--owner-arns",
    ]  # fmt: skip
    assert create.positional == ()
    with pytest.raises(TypeError):
        create.options["--new"] = {}


def test_required_comes_from_the_shape_except_for_idempotency_tokens(models):
    options = models.operation("widgets", "create-widget").options
    assert options["--widget-name"]["required"] is True
    assert options["--color"]["required"] is False
    # The CLI fills an idempotency token in, so it never asks for one.
    assert options["--client-token"]["required"] is False


def test_a_boolean_member_gives_a_flag_and_its_negation(models):
    options = models.operation("widgets", "create-widget").options
    assert options["--dry-run"] == {"member": "dryRun", "type": "boolean", "required": True}
    assert options["--no-dry-run"] == {
        "member": "dryRun", "type": "boolean", "required": False, "negative": True,
    }  # fmt: skip


def test_limits_enums_and_inner_names_are_kept(models):
    options = models.operation("widgets", "create-widget").options
    assert options["--widget-name"] == {
        "member": "widgetName", "type": "string", "required": True, "min": 3, "max": 64,
    }  # fmt: skip
    assert options["--color"]["enum"] == ["RED", "GREEN", "BLUE"]
    assert (options["--weight"]["min"], options["--weight"]["max"]) == (1, 500)
    assert options["--dimensions"]["members"] == ["width", "height"]
    assert options["--owner-arns"] == {
        "member": "ownerARNs", "type": "list", "required": False, "min": 1, "max": 10,
        "items": "string",
    }  # fmt: skip
    assert options["--tags"]["type"] == "map"
    assert options["--blueprint"]["type"] == "blob"


def test_sdk_extras_are_merged_into_the_model(models):
    delete = models.operation("widgets", "delete-widget")
    assert list(delete.options) == ["--widget-id", "--source-region"]


def test_a_paginated_operation_takes_the_paging_options(models):
    listing = models.operation("widgets", "list-widgets").options
    paging = {"member": None, "required": False, "cli": "pagination"}
    assert listing["--starting-token"] == {**paging, "type": "string"}
    assert listing["--max-items"] == {**paging, "type": "integer"}
    assert listing["--page-size"] == {**paging, "type": "integer"}
    # The model's own token and limit stay usable.
    assert {"--next-token", "--max-results"} <= set(listing)
    # No limit key in the paginator: no --page-size.
    parts = models.operation("widgets", "list-parts").options
    assert "--max-items" in parts and "--page-size" not in parts
    assert "--max-items" not in models.operation("widgets", "create-widget").options


def test_a_blob_response_body_goes_to_a_positional_outfile(models):
    blueprint = models.operation("widgets", "get-widget-blueprint")
    assert blueprint.positional == ("outfile",)
    # Such an operation has no --cli-input-json, though GLOBAL_OPTIONS lists it.
    assert match_option(blueprint, "--cli-input-json") is None
    assert match_option(blueprint, "--widget-id") == "--widget-id"


def test_global_options_are_those_of_cli_v1():
    assert {
        "--region", "--output", "--query", "--profile", "--endpoint-url", "--debug",
        "--no-verify-ssl", "--no-paginate", "--no-sign-request", "--ca-bundle", "--color",
        "--cli-read-timeout", "--cli-connect-timeout", "--version",
        "--cli-input-json", "--generate-cli-skeleton",
        "--starting-token", "--page-size", "--max-items",
    } <= GLOBAL_OPTIONS  # fmt: skip
    # CLI v2 only.
    assert not {"--cli-binary-format", "--no-cli-pager", "--cli-auto-prompt"} & GLOBAL_OPTIONS


def test_a_data_directory_without_cli_json_is_read_as_cli_v1(models, tmp_path):
    assert models.cli is aws.CLI_V1
    assert (models.cli.major, models.cli.top_level) == (1, aws.TOP_LEVEL_OPTIONS)
    assert models.operation("widgets", "create-widget").cli is aws.CLI_V1
    # A file that cannot be read as the CLI's option list decides nothing either.
    for text in ("not json", "[]", '{"options": 3}', '{"description": "no options"}'):
        (tmp_path / "cli.json").write_text(text, encoding="utf-8")
        assert ServiceModels(tmp_path).cli is aws.CLI_V1


@pytest.mark.parametrize(
    "token, expected",
    [
        ("--widget-name", "--widget-name"),
        ("--widget-name=bolt", "--widget-name"),
        ("--region", "--region"),
        ("--cli-input-json", "--cli-input-json"),
        # argparse takes a prefix that fits one option only.
        ("--widget", "--widget-name"),
        ("--col", "--color"),
        ("--endpoint", "--endpoint-url"),
        ("--no-dry", "--no-dry-run"),
        # The top-level parser sees the token first: a prefix of two of its options is an
        # error there, whatever the operation has.
        ("--c", None),
        # ... and a prefix of one of them is that option, even when the operation has a
        # `--dry-run` it would also fit. Checked against the real CLI: `--d` turns on --debug.
        ("--d", "--debug"),
        ("--name", None),
        ("--max-items", None),
        ("--cli-binary-format", None),
        ("widget-name", None),
        ("--", None),
    ],
)
def test_match_option_follows_the_cli_parsers(models, token, expected):
    assert match_option(models.operation("widgets", "create-widget"), token) == expected


# --- customizations -------------------------------------------------------------------------


def test_cli_customizations_are_applied_from_the_table(models, monkeypatch):
    monkeypatch.setitem(aws._CUSTOM, "widgets", {
        "delete-widget": None,
        "remove-widget": {"api": "DeleteWidget", "rename": {"widget-id": "id"}},
        "create-widget": {
            "remove": ["blueprint"],
            "rename": {"color": "paint", "no-dry-run": "for-real"},
            "alias": {"widget-arns": "owner-arns"},
            "add": {"blueprint-file": "string!", "count": "integer"},
            "optional": ["widget-name"],
        },
        "list-parts": {"positional": ["outfile"]},
    })  # fmt: skip
    assert "delete-widget" not in models.operations("widgets")
    assert models.operation("widgets", "delete-widget") is None
    removed = models.operation("widgets", "remove-widget")
    assert removed.api_name == "DeleteWidget"
    assert removed.options["--id"]["member"] == "widgetId"
    options = models.operation("widgets", "create-widget").options
    assert "--blueprint" not in options and "--color" not in options
    assert options["--paint"]["member"] == "color"
    assert options["--for-real"]["negative"] is True and "--no-dry-run" not in options
    assert options["--widget-arns"] == {
        **options["--owner-arns"], "required": False, "alias_of": "--owner-arns",
    }  # fmt: skip
    assert options["--blueprint-file"] == {
        "member": None, "type": "string", "required": True, "cli": "custom",
    }  # fmt: skip
    assert options["--count"]["required"] is False
    assert options["--widget-name"]["required"] is False
    assert models.operation("widgets", "list-parts").positional == ("outfile",)


def test_the_customization_table_is_well_formed():
    keys = {"api", "remove", "rename", "alias", "add", "optional", "positional"}
    for names, change in aws._CUSTOM_TABLE.items():
        assert len(names.split()) >= 2, names
        assert change is None or (change and set(change) <= keys), names
    # In the v2 table an empty entry is allowed: it takes a v1 customization away.
    for names, change in aws._CUSTOM_TABLE_V2.items():
        assert len(names.split()) >= 2, names
        assert change is None or set(change) <= keys, names
        if change == {}:
            service, *operations = names.split()
            assert all(name in aws._CUSTOM[service] for name in operations), names


# --- CLI v2 ---------------------------------------------------------------------------------

# The `options` of awscli/data/cli.json in AWS CLI 2.43.2, without the help texts.
V2_CLI_JSON = {
    "description": "The AWS Command Line Interface is a unified tool to manage your services.",
    "options": {
        "debug": {"action": "store_true"},
        "endpoint-url": {},
        "no-verify-ssl": {"action": "store_false", "dest": "verify_ssl"},
        "no-paginate": {"action": "store_false", "dest": "paginate"},
        "output": {"choices": ["json", "text", "table", "yaml", "yaml-stream", "off"]},
        "query": {},
        "profile": {},
        "region": {},
        "version": {"action": "version"},
        "color": {"choices": ["on", "off", "auto"], "default": "auto"},
        "no-sign-request": {"action": "store_false", "dest": "sign_request"},
        "ca-bundle": {"dest": "ca_bundle"},
        "cli-read-timeout": {"dest": "read_timeout", "type": "int"},
        "cli-connect-timeout": {"dest": "connect_timeout", "type": "int"},
        "cli-binary-format": {"choices": ["base64", "raw-in-base64-out"]},
        "no-cli-pager": {"action": "store_true"},
        "cli-auto-prompt": {"action": "store_true"},
        "no-cli-auto-prompt": {"action": "store_true"},
        "cli-error-format": {"choices": ["legacy", "json", "yaml", "text", "table", "enhanced"]},
        "help": {"action": "store_true"},
    },
}


@pytest.fixture
def v2_models(tmp_path):
    """The synthetic models as an export from a CLI v2 image: the same files and a cli.json."""
    data_dir = tmp_path / "awscli==2.43.2"
    shutil.copytree(FIXTURES, data_dir)
    (data_dir / aws.CLI_OPTIONS_FILE).write_text(json.dumps(V2_CLI_JSON), encoding="utf-8")
    return ServiceModels(data_dir)


def test_cli_json_tells_a_v2_export_from_a_v1_one(v2_models, tmp_path):
    cli = v2_models.cli
    assert cli.major == 2
    assert {"--cli-binary-format", "--no-cli-pager", "--cli-error-format"} <= cli.top_level
    assert "--v2-debug" not in cli.top_level
    assert {"--no-cli-pager", "--cli-auto-prompt", "--debug", "--no-sign-request"} <= cli.flags
    assert not {"--cli-binary-format", "--region", "--output"} & cli.flags
    assert cli.generic == aws.GENERIC_OPTIONS | {"--cli-input-yaml"}
    assert v2_models.services() == ["configservice", "widgets"]
    # The cli.json of awscli 1.46.3 has the first fourteen options and `v2-debug`: that is
    # CLI v1, with the options this module lists.
    options = dict(list(V2_CLI_JSON["options"].items())[:14])
    options["v2-debug"] = {"action": "store_true", "dest": "v2_debug"}
    (tmp_path / "cli.json").write_text(json.dumps({"options": options}), encoding="utf-8")
    assert ServiceModels(tmp_path).cli == aws.CLI_V1


@pytest.mark.parametrize(
    "token, expected",
    [
        ("--cli-binary-format", "--cli-binary-format"),
        ("--cli-binary-format=raw-in-base64-out", "--cli-binary-format"),
        ("--no-cli-pager", "--no-cli-pager"),
        ("--cli-input-yaml", "--cli-input-yaml"),
        ("--cli-input-json", "--cli-input-json"),
        ("--widget", "--widget-name"),
        # Checked against the real CLI: seven top-level options start with --c in v2.
        ("--c", None),
        ("--cli-b", "--cli-binary-format"),
        ("--name", None),
        # CLI v1 only.
        ("--v2-debug", None),
    ],
)
def test_match_option_under_cli_v2(v2_models, models, token, expected):
    assert match_option(v2_models.operation("widgets", "create-widget"), token) == expected
    if expected in {"--cli-binary-format", "--no-cli-pager", "--cli-input-yaml"}:
        assert match_option(models.operation("widgets", "create-widget"), token) is None


def test_an_operation_with_an_outfile_has_no_cli_input_yaml_either(v2_models):
    blueprint = v2_models.operation("widgets", "get-widget-blueprint")
    assert match_option(blueprint, "--cli-input-yaml") is None
    assert match_option(blueprint, "--cli-binary-format") == "--cli-binary-format"


def test_inspect_command_under_cli_v2(v2_models, models):
    argv = "aws widgets create-widget --cli-binary-format raw-in-base64-out --name x".split()
    found = inspect_command(v2_models, argv)
    assert found["unknown_options"] == ["--name"]
    assert found["other_version_options"] == []
    # A v2 flag before the service takes no value, so the service is still found.
    argv = "aws --no-cli-pager --cli-error-format json widgets list-widgets --nope".split()
    found = inspect_command(v2_models, argv)
    assert (found["status"], found["operation"]) == ("ok", "list-widgets")
    assert found["unknown_options"] == ["--nope"]
    # What only CLI v1 has is set apart, as the v2 options are under a v1 target.
    argv = "aws widgets list-widgets --v2-debug --cli-input-yaml x".split()
    assert inspect_command(v2_models, argv)["other_version_options"] == ["--v2-debug"]
    assert inspect_command(models, argv)["other_version_options"] == ["--cli-input-yaml"]


def test_a_wrong_model_cannot_make_a_doc_bug_under_either_cli(v2_models, models):
    """`option_not_in_model` needs the run and the model to name the same option, so models
    of the wrong CLI version, or a wrong customization, leave a failure undecided."""
    usage = "\nusage: aws [options] <command> <subcommand> [<subcommand> ...] [parameters]\n\n"
    said = usage + "\naws: [ERROR]: Unknown options: "  # as CLI 2.43.2 prints it

    def triage(code, outcome, error, version):
        run = {"level": "V1", "outcome": outcome, "error": error}
        return rules.classify(
            {"code": code, "run": run}, lambda argv: inspect_command(version, argv)
        )

    code = "aws widgets create-widget --name bolt"
    # v2 adds a suggestion after the message; the rule still reads the option list.
    error = said + "--name, bolt\n\nMaybe you meant:\n  * --widget-name (instead of --name)\n"
    assert (
        triage(code, "rejected_unknown_option", error, v2_models)["rule"] == "option_not_in_model"
    )
    # The model flags an option CLI v2 accepted (v1 models used for a v2 run): no triage.
    binary = "aws widgets create-widget --widget-name bolt --cli-binary-format base64"
    assert inspect_command(models, binary.split())["unknown_options"] == ["--cli-binary-format"]
    connect = '\naws: [ERROR]: Could not connect to the endpoint URL: "http://127.0.0.1:9/"\n'
    assert triage(binary, "accepted_by_cli", connect, models) is None
    # CLI v2 rejects an option that the v1 models know: the model does not confirm the run.
    debug = "aws widgets create-widget --widget-name bolt --v2-debug"
    assert triage(debug, "rejected_unknown_option", said + "--v2-debug\n", models) is None
    # ... and the v2 models say it belongs to the other version: a question for a person.
    assert triage(debug, "rejected_unknown_option", said + "--v2-debug\n", v2_models) is None
    # v1 models on a v2 run that failed for another reason: the v2-only option keeps the
    # rule from firing.
    both = binary + " --name x"
    assert triage(both, "rejected_unknown_option", said + "--name, x\n", models) is None
    assert triage(both, "rejected_unknown_option", said + "--name, x\n", v2_models)["class"] == (
        "doc_bug"
    )
    # The model flags one option and the CLI reported another: no agreement, no class.
    assert triage(code, "rejected_unknown_option", said + "--colour, red\n", v2_models) is None


def test_custom_commands_are_those_of_the_cli_version(v2_models, models):
    assert models.is_custom_command("ecr", "get-login")
    assert not v2_models.is_custom_command("ecr", "get-login")
    assert v2_models.is_custom_command("ecr", "get-login-password")
    assert v2_models.is_custom_command("ddb", "select")
    assert v2_models.is_custom_command("configure", "sso")
    assert not models.is_custom_command("ddb", "select")
    assert not models.is_custom_command("configure", "sso")
    for version in (models, v2_models):
        assert version.is_custom_command("s3", "cp") and version.is_custom_command(
            "widgets", "wait"
        )


def test_the_v2_table_changes_only_what_it_names(v2_models, models, monkeypatch):
    assert aws._CUSTOM_V2["ec2"] == aws._CUSTOM["ec2"]
    assert aws._CUSTOM_V2["sso"] == {"logout": None} and "sso" not in aws._CUSTOM
    assert aws._CUSTOM["mturk"]["list-hi-ts-for-qualification-type"]["api"]
    assert aws._CUSTOM_V2["mturk"]["list-hi-ts-for-qualification-type"] == {}
    assert aws._CUSTOM_V2["mturk"]["list-qualification-types"] == {
        "rename": {"query": "types-query"}
    }
    monkeypatch.setitem(aws._CUSTOM, "widgets", {
        "remove-widget": {"api": "DeleteWidget"},
        "list-parts": None,
    })  # fmt: skip
    monkeypatch.setitem(aws._CUSTOM_V2, "widgets", {
        "remove-widget": {},
        "list-parts": None,
        "create-widget": {"rename": {"color": "paint"}},
    })  # fmt: skip
    assert models.operation("widgets", "remove-widget").api_name == "DeleteWidget"
    assert "--color" in models.operation("widgets", "create-widget").options
    assert v2_models.operation("widgets", "remove-widget") is None
    assert v2_models.operation("widgets", "list-parts") is None
    assert "--paint" in v2_models.operation("widgets", "create-widget").options
    assert v2_models.operation("widgets", "delete-widget").cli.major == 2


def test_cli_v2_has_its_own_service_names_and_special_names(tmp_path):
    model = {"operations": {"UpdateOTelEnrichment": {}, "GetOTelEnrichment": {}}, "shapes": {}}
    for directory in ("eventbridgev2", "agenttoolkit", "amplifygen3", "s3"):
        target = tmp_path / directory / "2026-01-01"
        target.mkdir(parents=True)
        (target / "service-2.json").write_text(json.dumps(model), encoding="utf-8")
    assert ServiceModels(tmp_path).services() == ["agenttoolkit", "amplifygen3", "eventbridgev2",
                                                  "s3api"]  # fmt: skip
    v1_names = ServiceModels(tmp_path).operations("eventbridgev2")
    assert v1_names == ["get-otel-enrichment", "update-o-tel-enrichment"]
    (tmp_path / "cli.json").write_text(json.dumps(V2_CLI_JSON), encoding="utf-8")
    v2 = ServiceModels(tmp_path)
    assert v2.services() == ["agent-toolkit", "amplifygen3-api", "eventsv2", "s3api"]
    assert v2.operations("eventsv2") == ["get-otel-enrichment", "update-otel-enrichment"]
    assert (
        v2.is_custom_command("amplifygen3", "deploy") and v2.operation("amplifygen3", "x") is None
    )
    assert xform_name("UpdateOTelEnrichment") == "update-o-tel-enrichment"
    assert xform_name("UpdateOTelEnrichment", special=aws._SPECIAL_NAMES_V2) == (
        "update-otel-enrichment"
    )


def test_custom_commands_are_not_operations(models):
    assert models.is_custom_command("s3", "cp")
    assert models.is_custom_command("configure", "set")
    assert models.is_custom_command("deploy", "push")
    assert models.is_custom_command("widgets", "help")
    # `wait` exists where the service has a waiters file.
    assert models.is_custom_command("widgets", "wait")
    assert not models.is_custom_command("configservice", "wait")
    assert not models.is_custom_command("widgets", "create-widget")
    assert not models.is_custom_command("s3", "create-widget")
    assert models.operation("s3", "cp") is None


# --- output shapes --------------------------------------------------------------------------


def test_the_output_shape_is_resolved_with_member_names(models):
    output = models.operation("widgets", "create-widget").output
    assert output == {
        "type": "structure",
        "shape": "CreateWidgetResponse",
        "members": {
            "widgetId": {"type": "string"},
            "widgetName": {"type": "string"},
            "status": {"type": "string"},
            "dimensions": {
                "type": "structure",
                "shape": "Dimensions",
                "members": {"width": {"type": "integer"}, "height": {"type": "integer"}},
            },
        },
    }


def test_lists_maps_documents_and_recursion_in_the_output_shape(models):
    output = models.operation("widgets", "list-widgets").output
    widget = output["members"]["widgets"]["member"]
    assert output["members"]["widgets"]["type"] == "list"
    assert widget["members"]["tags"] == {
        "type": "map", "shape": "TagMap", "key": {"type": "string"}, "value": {"type": "string"},
    }  # fmt: skip
    assert widget["members"]["metadata"] == {"type": "document"}
    part = widget["members"]["parts"]["member"]
    assert part["shape"] == "Part"
    # A part holds parts: the inner reference names the enclosing list.
    assert part["members"]["children"] == {"type": "recursive", "shape": "PartList"}
    assert widget["members"]["partsByName"]["value"]["members"]["partId"] == {"type": "string"}


def test_a_paginated_output_can_hold_the_clis_own_next_token(models):
    members = models.operation("widgets", "list-parts").output["members"]
    assert list(members) == ["parts", "marker", "NextToken"]
    assert members["NextToken"] == {"type": "string", "cli": "pagination"}
    assert "NextToken" not in models.operation("widgets", "create-widget").output["members"]


def test_an_operation_that_returns_nothing_has_no_output(models):
    assert models.operation("widgets", "delete-widget").output is None


# --- chunks ---------------------------------------------------------------------------------


def test_one_chunk_per_operation(models):
    chunks = {chunk["id"]: chunk for chunk in models.chunks()}
    assert list(chunks) == [
        "aws:configservice:describe-rules",
        "aws:widgets:create-widget",
        "aws:widgets:delete-widget",
        "aws:widgets:get-widget-blueprint",
        "aws:widgets:list-parts",
        "aws:widgets:list-widget-arns",
        "aws:widgets:list-widgets",
    ]
    assert all(set(chunk) == {"id", "source", "text"} for chunk in chunks.values())
    assert {chunk["source"] for chunk in chunks.values()} == {"service_model"}
    assert chunks["aws:widgets:create-widget"]["text"] == (
        "widgets create-widget (CreateWidget) input: "
        "--widget-name widgetName (string, required, min 3, max 64), "
        "--color color (string, one of RED|GREEN|BLUE), "
        "--client-token clientToken (string), "
        "--dry-run | --no-dry-run dryRun (boolean, required), "
        "--weight weight (integer, min 1, max 500), "
        "--tags tags (map), "
        "--dimensions dimensions (structure), "
        "--part-ids partIds (list), "
        "--blueprint blueprint (blob), "
        "--owner-arns ownerARNs (list, min 1, max 10); "
        "output: widgetId, widgetName, status, dimensions"
    )
    assert chunks["aws:widgets:get-widget-blueprint"]["text"] == (
        "widgets get-widget-blueprint (GetWidgetBlueprint) input: "
        "--widget-id widgetId (string, required), outfile (positional); "
        "output: blueprint, contentType"
    )
    assert chunks["aws:widgets:list-widgets"]["text"].endswith(
        "--status status (string, one of PENDING|ACTIVE); paginated; output: widgets, nextToken"
    )
    assert chunks["aws:widgets:list-widget-arns"]["text"] == (
        "widgets list-widget-arns (ListWidgetARNs) input: none; output: widgetARNs"
    )


# --- one command line -----------------------------------------------------------------------


def test_inspect_command_names_the_options_the_operation_does_not_have(models):
    argv = ["aws", "widgets", "create-widget", "--name", "bolt", "--dry-run", "--colour=RED"]
    assert inspect_command(models, argv) == {
        "status": "ok",
        "service": "widgets",
        "operation": "create-widget",
        "unknown_options": ["--name", "--colour"],
        "other_version_options": [],
    }


def test_inspect_command_accepts_what_the_cli_accepts(models):
    argv = "aws widgets create-widget --widget-name bolt --widget n --region us-east-1 --debug"
    assert inspect_command(models, argv.split())["unknown_options"] == []
    paged = "aws widgets list-widgets --max-items 5 --starting-token abc --no-paginate"
    assert inspect_command(models, paged.split())["unknown_options"] == []


def test_inspect_command_skips_top_level_options_before_the_service(models):
    argv = "aws --region us-east-1 --debug --output=json widgets list-widgets --nope".split()
    found = inspect_command(models, argv)
    assert (found["service"], found["operation"]) == ("widgets", "list-widgets")
    assert found["unknown_options"] == ["--nope"]


def test_inspect_command_sets_options_of_another_cli_version_apart(models):
    argv = "aws widgets create-widget --cli-binary-format raw-in-base64-out --name x".split()
    found = inspect_command(models, argv)
    assert found["unknown_options"] == ["--cli-binary-format", "--name"]
    assert found["other_version_options"] == ["--cli-binary-format"]


@pytest.mark.parametrize(
    "argv, status",
    [
        ("aws widgets make-widget --widget-name x", "unknown_operation"),
        ("aws gadgets create-gadget", "unknown_service"),
        ("aws s3 cp a b --nope", "custom_command"),
        ("aws widgets help", "custom_command"),
        ("aws widgets", "not_a_command"),
        ("aws --region", "not_a_command"),
        ("", "not_a_command"),
    ],
)
def test_inspect_command_says_when_there_is_no_modeled_operation(models, argv, status):
    found = inspect_command(models, argv.split())
    assert found["status"] == status
    assert found["unknown_options"] == []


def test_evidence_starts_with_the_commands_own_operation(models):
    argv = "aws widgets create-widget --name bolt".split()
    evidence = evidence_for(models, argv)
    assert evidence[0].startswith("widgets create-widget (CreateWidget) input: --widget-name")
    assert len(evidence) == 1


def test_evidence_adds_the_operations_that_take_the_unknown_options(models):
    # --widget-id belongs to two other operations: the doc may have named the wrong one.
    evidence = evidence_for(models, "aws widgets list-widgets --widget-id w-1".split())
    assert [chunk.split(" (")[0] for chunk in evidence] == [
        "widgets list-widgets",
        "widgets delete-widget",
        "widgets get-widget-blueprint",
    ]
    assert (
        evidence_for(models, "aws widgets list-widgets --widget-id w-1".split(), limit=2)
        == (evidence[:2])
    )


def test_no_evidence_for_what_is_not_a_modeled_operation(models):
    assert evidence_for(models, "aws s3 cp a b".split()) == []
    assert evidence_for(models, "aws widgets make-widget".split()) == []


def test_search_ranks_the_operations_of_one_service_by_shared_words(models):
    found = search(models, "widgets", "widgets get-widget-blueprint outfile")
    assert found[0].startswith("widgets get-widget-blueprint ")
    assert all(chunk.startswith("widgets ") for chunk in found) and len(found) <= 3
    assert search(models, "widgets", "blueprint")[0].startswith("widgets create-widget ")
    assert search(models, "widgets", "zzz") == []
    assert search(models, "gadgets", "widget") == []


def test_a_long_description_is_cut_to_option_names_nearest_first(models):
    operation = models.operation("widgets", "create-widget")
    assert describe(operation) == describe(operation, limit=10_000)
    short = describe(operation, near=["--colour"], limit=120)
    assert short.startswith("widgets create-widget (CreateWidget) options: --color, ")
    assert len(short) <= 125 and short.endswith(", ...")


# --- loading --------------------------------------------------------------------------------


def test_models_are_loaded_one_service_at_a_time(models, monkeypatch):
    read = []
    real = aws._read

    def spy(path):
        read.append(path.parent.parent.name)
        return real(path)

    monkeypatch.setattr(aws, "_read", spy)
    models.services()
    assert read == []
    models.operation("widgets", "create-widget")
    models.operation("widgets", "list-widgets")
    assert set(read) == {"widgets"} and len(read) == 3  # model, extras and paginators, once


def test_gzipped_models_are_read(tmp_path):
    for source in (FIXTURES / "widgets" / "2024-05-01").glob("*.json"):
        target = tmp_path / "widgets" / "2024-05-01" / (source.name + ".gz")
        target.parent.mkdir(parents=True, exist_ok=True)
        with gzip.open(target, "wb") as handle:
            handle.write(source.read_bytes())
    zipped = ServiceModels(tmp_path)
    assert zipped.services() == ["widgets"]
    assert "--source-region" in zipped.operation("widgets", "delete-widget").options
    assert "--max-items" in zipped.operation("widgets", "list-widgets").options


# --- export ---------------------------------------------------------------------------------


def archive(files):
    stream = io.BytesIO()
    with tarfile.open(fileobj=stream, mode="w") as tar:
        for name, content in files.items():
            info = tarfile.TarInfo(name)
            info.size = len(content)
            tar.addfile(info, io.BytesIO(content))
    stream.seek(0)
    return stream


def test_only_model_files_leave_the_archive(tmp_path):
    dest = tmp_path / "models"
    copied = aws._extract_models(
        archive({
            "data/widgets/2024-05-01/service-2.json": b"{}",
            "data/widgets/2024-05-01/service-2.sdk-extras.json": b"{}",
            "data/widgets/2024-05-01/paginators-1.json": b"{}",
            "data/widgets/2024-05-01/waiters-2.json": b"{}",
            "data/widgets/2024-05-01/endpoint-rule-set-1.json": b"{}",
            "data/widgets/2024-05-01/examples-1.json": b"{}",
            "data/endpoints.json": b"{}",
            "data/widgets/../../service-2.json": b"{}",
            "data/../2024-05-01/service-2.json": b"{}",
            "data/widgets/2024-05-01/deeper/service-2.json": b"{}",
        }),
        dest,
    )  # fmt: skip
    assert copied == 4
    assert sorted(path.relative_to(dest).as_posix() for path in dest.rglob("*.json")) == [
        "widgets/2024-05-01/paginators-1.json",
        "widgets/2024-05-01/service-2.json",
        "widgets/2024-05-01/service-2.sdk-extras.json",
        "widgets/2024-05-01/waiters-2.json",
    ]
    assert list(tmp_path.iterdir()) == [dest]


def test_what_is_not_an_archive_copies_nothing(tmp_path):
    assert aws._extract_models(io.BytesIO(b""), tmp_path) == 0
    assert list(tmp_path.iterdir()) == []


class FakeDocker:
    """Stands in for the docker client: records the calls and copies the fixtures."""

    def __init__(self, found_at=None, cli_json=None):
        self.found_at = found_at
        self.cli_json = cli_json
        self.calls = []
        self.tried = []
        self.files = []

    def docker(self, *args, check=True):
        self.calls.append(args)
        if args[0] == "create":
            return "0123abcd\n"
        if args[0] == "image":
            return '["PATH=/usr/local/bin","PYTHON_VERSION=3.12.7"]\n'
        return ""

    def copy(self, container, source, dest):
        self.tried.append(source)
        if source != self.found_at:
            return False
        shutil.copytree(FIXTURES, dest, dirs_exist_ok=True)
        return True

    def copy_file(self, container, path):
        self.files.append(path)
        return self.cli_json


@pytest.fixture
def fake_docker(monkeypatch):
    def install(found_at=None, cli_json=None):
        fake = FakeDocker(found_at, cli_json)
        monkeypatch.setattr(aws, "_docker", fake.docker)
        monkeypatch.setattr(aws, "_copy_models", fake.copy)
        monkeypatch.setattr(aws, "_copy_file", fake.copy_file)
        return fake

    return install


VENDORED = "/usr/local/lib/python3.12/site-packages/awscli/botocore/data"
SEPARATE = "/usr/local/lib/python3.12/site-packages/botocore/data"
V2_INSTALL = "/usr/local/aws-cli/v2/current/dist/awscli/botocore/data"


def test_export_finds_the_models_of_a_cli_v2_install(tmp_path, fake_docker):
    fake = fake_docker(found_at=V2_INSTALL, cli_json=json.dumps(V2_CLI_JSON).encode())
    dest = tmp_path / "cache" / "awscli==2.43.2"
    assert aws.export_models("docproof-sandbox-v2", dest) == dest
    # A pip install under the image's own Python is tried first, then the v2 installer's
    # directory, before any other Python version.
    assert fake.tried == [VENDORED, SEPARATE, V2_INSTALL]
    assert fake.files == ["/usr/local/aws-cli/v2/current/dist/awscli/data/cli.json"]
    exported = ServiceModels(dest)
    assert exported.cli.major == 2 and exported.services() == ["configservice", "widgets"]
    assert [call[0] for call in fake.calls] == ["create", "image", "rm"]


def test_export_keeps_the_cli_json_of_a_cli_v1_install(tmp_path, fake_docker):
    fake = fake_docker(found_at=VENDORED)
    aws.export_models("the-image", tmp_path / "vendored")
    fake = fake_docker(found_at=SEPARATE, cli_json=b'{"options": {"region": {}}}')
    dest = aws.export_models("the-image", tmp_path / "separate")
    # Both layouts keep the CLI's data in the awscli package.
    assert fake.files == ["/usr/local/lib/python3.12/site-packages/awscli/data/cli.json"]
    assert aws._cli_options_path(VENDORED) == fake.files[0]
    assert (dest / "cli.json").read_bytes() == b'{"options": {"region": {}}}'
    # An image without one still exports; such a directory is read as CLI v1.
    assert not (tmp_path / "vendored" / "cli.json").exists()
    assert ServiceModels(tmp_path / "vendored").cli is aws.CLI_V1


def test_a_file_that_cannot_be_copied_is_none(monkeypatch):
    monkeypatch.setattr(aws, "_DOCKER", "docproof-no-such-docker-binary")
    assert aws._copy_file(
        "0123abcd", "/usr/local/aws-cli/v2/current/dist/awscli/data/cli.json"
    ) is (None)


def test_export_creates_copies_and_removes_a_container_without_running_it(tmp_path, fake_docker):
    fake = fake_docker(found_at=VENDORED)
    dest = tmp_path / "cache" / "awscli==1.46.3"
    assert aws.export_models("the-image", dest) == dest
    assert ServiceModels(dest).services() == ["configservice", "widgets"]
    assert [call[0] for call in fake.calls] == ["create", "image", "rm"]
    assert fake.calls[0] == ("create", "the-image")
    assert fake.calls[-1] == ("rm", "--force", "0123abcd")
    # The image's own Python version is tried first, botocore inside awscli before the rest.
    assert fake.tried == [VENDORED]
    assert list(dest.parent.iterdir()) == [dest]


def test_export_finds_a_separate_botocore_package(tmp_path, fake_docker):
    fake = fake_docker(found_at=SEPARATE)
    aws.export_models("the-image", tmp_path / "models")
    assert fake.tried == [VENDORED, SEPARATE]


def test_export_fails_cleanly_when_the_image_has_no_models(tmp_path, fake_docker):
    fake = fake_docker(found_at=None)
    dest = tmp_path / "models"
    with pytest.raises(aws.ExportError, match="no botocore data"):
        aws.export_models("the-image", dest)
    assert fake.calls[-1] == ("rm", "--force", "0123abcd")
    assert list(tmp_path.iterdir()) == []


def test_export_returns_an_existing_export_untouched(tmp_path, fake_docker):
    fake = fake_docker(found_at=VENDORED)
    dest = tmp_path / "models"
    aws.export_models("the-image", dest)
    calls = len(fake.calls)
    assert aws.export_models("the-image", dest) == dest
    assert len(fake.calls) == calls


def test_export_refuses_a_directory_that_holds_something_else(tmp_path, fake_docker):
    fake = fake_docker(found_at=VENDORED)
    (tmp_path / "notes.txt").write_text("keep me")
    with pytest.raises(FileExistsError):
        aws.export_models("the-image", tmp_path)
    assert fake.calls == []
    assert (tmp_path / "notes.txt").read_text() == "keep me"


def test_a_docker_failure_is_an_export_error(monkeypatch, tmp_path):
    monkeypatch.setattr(aws, "_DOCKER", "docproof-no-such-docker-binary")
    with pytest.raises(aws.ExportError, match="docker create failed"):
        aws.export_models("the-image", tmp_path / "models")
    assert list(tmp_path.iterdir()) == []


def test_default_cache_is_under_dot_docproof():
    assert aws.default_cache("awscli==1.46.3") == Path(".docproof/models/awscli==1.46.3")
    assert aws.default_cache("../../etc").parent == Path(".docproof/models")
    assert aws.default_cache("awscli>=1.46:latest") == Path(".docproof/models/awscli_=1.46_latest")


# --- the real models ------------------------------------------------------------------------


@pytest.fixture(scope="module")
def sandbox_problem():
    try:
        runner.check_ready()
    except SandboxError as exc:
        return str(exc)
    return None


@pytest.fixture(autouse=True)
def _skip_docker_tests_without_docker(request):
    if request.node.get_closest_marker("docker"):
        problem = request.getfixturevalue("sandbox_problem")
        if problem:
            pytest.skip(problem)


@pytest.fixture(scope="module")
def real_models(tmp_path_factory, sandbox_problem):
    # Module scope is set up before the function-scoped skip above, so it must skip itself.
    if sandbox_problem:
        pytest.skip(sandbox_problem)
    dest = tmp_path_factory.mktemp("models") / "sandbox"
    return ServiceModels(aws.export_models(runner.SandboxConfig().image, dest))


@pytest.mark.docker
def test_the_real_models_know_the_options_the_pilot_tripped_on(real_models):
    share = real_models.operation("omics", "create-share")
    assert share.api_name == "CreateShare"
    assert "--share-name" in share.options and "--name" not in share.options
    assert match_option(share, "--name") is None
    assert {"shareId", "shareName", "status"} <= set(share.output["members"])
    assert "name" not in share.output["members"]

    squash = real_models.operation("codecommit", "merge-pull-request-by-squash")
    assert "--author-name" in squash.options and "--name" not in squash.options

    assert "--work-unit-id" not in real_models.operation("lakeformation", "get-work-units").options
    results = real_models.operation("lakeformation", "get-work-unit-results")
    assert "--work-unit-id" in results.options

    invoke = real_models.operation("lambda", "invoke")
    assert "--cli-binary-format" not in invoke.options
    assert "--cli-binary-format" not in GLOBAL_OPTIONS
    assert match_option(invoke, "--cli-binary-format") is None
    assert invoke.positional == ("outfile",)


@pytest.mark.docker
def test_the_real_models_follow_the_clis_names(real_models):
    services = real_models.services()
    assert len(services) > 400
    assert {"s3api", "configservice", "deploy", "omics"} <= set(services)
    assert not {"s3", "config", "codedeploy", "configure"} & set(services)
    assert real_models.operation("s3api", "get-object").positional == ("outfile",)
    assert real_models.operation("runtime.sagemaker", "invoke-endpoint").service == (
        "sagemaker-runtime"
    )
    # Commands the CLI writes itself, and operations it takes away.
    assert real_models.operation("s3", "cp") is None and real_models.is_custom_command("s3", "cp")
    assert real_models.is_custom_command("ec2", "wait")
    assert real_models.operation("ec2", "wait") is None
    assert real_models.operation("lambda", "invoke-with-response-stream") is None
    # Options the CLI renames, adds and keeps under an old name.
    assert "--api-version" in real_models.operation("apigateway", "create-rest-api").options
    assert "--count" in real_models.operation("ec2", "run-instances").options
    mfa = real_models.operation("iam", "enable-mfa-device").options
    assert mfa["--authentication-code-1"]["alias_of"] == "--authentication-code1"
    # One of botocore's special-cased names.
    assert real_models.operation("storagegateway", "create-cached-iscsi-volume") is not None
    # Every operation the customization table names exists in this CLI version's models.
    for service, changes in aws._CUSTOM.items():
        assert service in services, service
        for name, change in changes.items():
            if change is not None:
                assert real_models.operation(service, name) is not None, (service, name)


@pytest.mark.docker
def test_the_real_models_give_chunks(real_models):
    for chunk in itertools.islice(real_models.chunks(), 200):
        service, name = chunk["id"].split(":")[1:]
        assert chunk["source"] == "service_model"
        assert chunk["text"].startswith(f"{service} {name} (")
