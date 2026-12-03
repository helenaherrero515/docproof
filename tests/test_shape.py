"""The documented output of a command against the output shape of its operation."""

from pathlib import Path

import pytest

from docproof.retrieve.sources.aws import ServiceModels
from docproof.verify.shape import output_is_reshaped, unknown_keys

FIXTURES = Path(__file__).parent / "fixtures" / "botocore"

SHARE = {
    "type": "structure",
    "shape": "CreateShareResponse",
    "members": {
        "shareId": {"type": "string"},
        "status": {"type": "string"},
        "shareName": {"type": "string"},
    },
}
INSTANCES = {
    "type": "structure",
    "shape": "Result",
    "members": {
        "Reservations": {
            "type": "list",
            "shape": "ReservationList",
            "member": {
                "type": "structure",
                "shape": "Reservation",
                "members": {
                    "Instances": {
                        "type": "list",
                        "shape": "InstanceList",
                        "member": {
                            "type": "structure",
                            "shape": "Instance",
                            "members": {
                                "InstanceId": {"type": "string"},
                                "Tags": {
                                    "type": "map",
                                    "shape": "TagMap",
                                    "key": {"type": "string"},
                                    "value": {
                                        "type": "structure",
                                        "shape": "Tag",
                                        "members": {"Value": {"type": "string"}},
                                    },
                                },
                                "Policy": {"type": "string"},
                                "Extra": {"type": "document"},
                            },
                        },
                    }
                },
            },
        }
    },
}
TREE = {
    "type": "structure",
    "shape": "Node",
    "members": {
        "Name": {"type": "string"},
        "Children": {
            "type": "list",
            "shape": "NodeList",
            "member": {"type": "recursive", "shape": "Node"},
        },
    },
}


def test_the_omics_case_reports_the_key_the_model_does_not_have():
    documented = {"shareId": "495c21bedc889d07d0ab69d710a6841e", "name": "my_Share-123"}
    assert unknown_keys(documented, SHARE) == ["name"]


def test_members_the_doc_leaves_out_are_fine():
    assert unknown_keys({"shareId": "1"}, SHARE) == []


def test_paths_go_through_lists_and_are_reported_once():
    documented = {
        "Reservations": [
            {"Instances": [{"InstanceId": "i-1", "Foo": 1}, {"Foo": 2}], "OwnerId": "1"},
        ]
    }
    assert unknown_keys(documented, INSTANCES) == [
        "Reservations[].Instances[].Foo",
        "Reservations[].OwnerId",
    ]


def test_map_keys_are_data_and_map_values_are_checked():
    documented = {
        "Reservations": [{"Instances": [{"Tags": {"anything": {"Value": "x", "Key": "y"}}}]}]
    }
    assert unknown_keys(documented, INSTANCES) == ["Reservations[].Instances[].Tags{}.Key"]


def test_nothing_is_checked_below_a_scalar_or_a_document():
    documented = {
        "Reservations": [
            {"Instances": [{"Policy": {"Version": "2012-10-17"}, "Extra": {"any": {"thing": 1}}}]}
        ]
    }
    assert unknown_keys(documented, INSTANCES) == []


def test_an_unknown_key_is_not_descended_into():
    assert unknown_keys({"Nope": {"Deeper": 1}}, SHARE) == ["Nope"]


def test_a_shape_that_contains_itself_is_followed():
    documented = {"Name": "a", "Children": [{"Name": "b", "Children": [{"Nme": "c"}]}]}
    assert unknown_keys(documented, TREE) == ["Children[].Children[].Nme"]


def test_an_elided_key_is_skipped():
    assert unknown_keys({"shareId": "1", "...": None}, SHARE) == []


@pytest.mark.parametrize(
    "documented, shape",
    [
        ({"a": 1}, None),
        (["a"], SHARE),
        ("text", SHARE),
        (None, SHARE),
        ({"a": 1}, "not a shape"),
    ],
)
def test_nothing_to_compare_gives_an_empty_list(documented, shape):
    assert unknown_keys(documented, shape) == []


def test_it_reads_the_output_of_a_real_operation():
    output = ServiceModels(FIXTURES).operation("widgets", "create-widget").output
    documented = {"widgetId": "w-1", "dimensions": {"width": 1, "depth": 2}, "name": "bolt"}
    assert unknown_keys(documented, output) == ["dimensions.depth", "name"]


@pytest.mark.parametrize(
    "argv, expected",
    [
        (["aws", "ec2", "describe-instances"], False),
        (["aws", "ec2", "describe-instances", "--output", "json"], False),
        (["aws", "ec2", "describe-instances", "--output=json"], False),
        (["aws", "ec2", "describe-instances", "--output", "text"], True),
        (["aws", "ec2", "describe-instances", "--output=table"], True),
        (["aws", "ec2", "describe-instances", "--query", "Reservations[].Instances[]"], True),
        (["aws", "ec2", "describe-instances", "--query=Reservations"], True),
        (["aws", "ec2", "run-instances", "--generate-cli-skeleton"], True),
        (["aws", "ec2", "describe-instances", "--output"], True),
    ],
)
def test_output_is_reshaped(argv, expected):
    assert output_is_reshaped(argv) is expected
