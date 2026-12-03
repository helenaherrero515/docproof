"""Shell parsing: what becomes an argument list, what is skipped, and why."""

import dataclasses

import pytest

from docproof.extract import shell
from docproof.extract.shell import ShellCommand, normalize, parse

FEATURES = {"pipeline", "redirect", "variable", "substitution", "list", "heredoc", "background"}


def test_normalize_joins_continuations_and_collapses_whitespace():
    assert normalize("aws s3 ls \\\n    --bucket  b\n") == "aws s3 ls --bucket b"
    assert normalize("  aws\ts3\n\n ls  ") == "aws s3 ls"
    assert normalize("aws s3 ls \\   \n--bucket b") == "aws s3 ls --bucket b"


def test_simple_command_is_split_with_quotes_removed():
    cmd = parse("aws s3api put-object \\\n    --bucket \"my bucket\" --key 'a b' --body c\\ d")
    assert cmd == ShellCommand(
        ("aws", "s3api", "put-object", "--bucket", "my bucket", "--key", "a b", "--body", "c d"),
        None,
        (),
    )


def test_result_is_frozen_and_features_are_sorted_known_names():
    cmd = parse("aws s3 ls 2> err.txt | sort &")
    assert cmd.features == ("background", "pipeline", "redirect")
    assert set(cmd.features) <= FEATURES
    with pytest.raises(dataclasses.FrozenInstanceError):
        cmd.skip = "x"


def test_pipeline_keeps_the_first_command():
    cmd = parse("aws kms decrypt --query Plaintext | base64 --decode > plain.txt")
    assert cmd.argv == ("aws", "kms", "decrypt", "--query", "Plaintext")
    assert cmd.skip is None
    assert cmd.features == ("pipeline", "redirect")


def test_pipe_without_spaces_ends_the_command():
    # directconnect/describe-connection-loa.rst: the pilot passed the pipe to the CLI.
    cmd = parse(
        "aws directconnect describe-connection-loa --connection-id dxcon-fh6ayh1d "
        "--output text --query loa.loaContent|base64 --decode > myLoaCfa.pdf"
    )
    assert cmd.argv[-2:] == ("--query", "loa.loaContent")
    assert cmd.skip is None
    assert cmd.features == ("pipeline", "redirect")


def test_redirections_are_dropped_and_recorded():
    cmd = parse("aws s3 ls > out.txt 2>&1")
    assert cmd == ShellCommand(("aws", "s3", "ls"), None, ("redirect",))


@pytest.mark.parametrize(
    ("code", "feature"),
    [
        ("aws s3 ls s3://$BUCKET", "variable"),
        ("aws s3 ls s3://${BUCKET}/x", "variable"),
        ('aws s3 ls "s3://$BUCKET"', "variable"),
        # A shell expands the positional parameter $5 here; the pilot's regex missed it.
        ('aws comprehend classify-document --text "win $5000"', "variable"),
        ("AWS_PROFILE=dev aws s3 ls", "variable"),
        ("aws s3 ls $(cat bucket.txt)", "substitution"),
        ("aws s3 ls `cat bucket.txt`", "substitution"),
        ('aws s3 ls "`cat bucket.txt`"', "substitution"),
        ("aws s3 cp <(cat a) s3://b/a", "substitution"),
        ("aws s3 ls | grep $NAME", "variable"),
        ("aws s3 ls $'a\\tb'", "variable"),
        ("aws s3 mb s3://b && aws s3 ls", "list"),
        ("aws s3 mb s3://b || true", "list"),
        ("aws s3 mb s3://b; aws s3 ls", "list"),
        ("aws s3 ls & aws s3 ls", "list"),
        ("aws s3 cp - s3://b/k <<EOF\nhello\nEOF", "heredoc"),
        ("aws s3 cp - s3://b/k <<< hello", "heredoc"),
    ],
)
def test_what_needs_a_shell_is_skipped(code, feature):
    cmd = parse(code)
    assert cmd.argv is None
    assert cmd.skip == "skipped_shell_features"
    assert feature in cmd.features


@pytest.mark.parametrize(
    "code", ["for i in 1 2; do aws s3 ls; done", "(aws s3 ls)", "if true; then aws s3 ls; fi"]
)
def test_compound_commands_are_skipped(code):
    assert parse(code).skip == "skipped_shell_features"
    assert parse(code).argv is None


def test_text_in_single_quotes_is_literal():
    # The two commands the pilot's regex skipped for no reason.
    query = parse("aws autoscaling describe-auto-scaling-groups --query 'Groups[?Name!=`null`]'")
    assert query == ShellCommand(
        ("aws", "autoscaling", "describe-auto-scaling-groups", "--query", "Groups[?Name!=`null`]"),
        None,
        (),
    )
    latest = parse("aws autoscaling create-auto-scaling-group --launch-template Version='$Latest'")
    assert latest.argv[-1] == "Version=$Latest"
    assert latest.skip is None
    assert latest.features == ()
    assert parse("aws x --y '$(date) ${HOME}'").argv == ("aws", "x", "--y", "$(date) ${HOME}")


def test_single_quotes_inside_double_quotes_do_not_protect():
    assert parse("""aws x --y "'$HOME'" """).skip == "skipped_shell_features"


def test_dollar_without_a_name_is_literal():
    assert parse('aws logs filter-log-events --filter-pattern "^ERROR$"').argv[-1] == "^ERROR$"
    assert parse("aws x --price 5$ \\$HOME").argv == ("aws", "x", "--price", "5$", "$HOME")


def test_operator_inside_quotes_is_text():
    # athena/create-named-query.rst: the pilot cut the command at " > " inside the query.
    cmd = parse("""aws athena create-named-query --query-string "a > 10 AND b = '\\"X\\"'" --w g""")
    assert cmd.argv == ("aws", "athena", "create-named-query", "--query-string") + (
        "a > 10 AND b = '\"X\"'",
        "--w",
        "g",
    )
    assert cmd.features == ()


@pytest.mark.parametrize("code", ["aws s3 ls 'oops", 'aws s3 ls "oops', "aws s3 ls 'a'\\''b"])
def test_unbalanced_quotes(code):
    assert parse(code) == ShellCommand(None, "skipped_unparseable_quotes", ())


def test_background_job_keeps_its_argv():
    assert parse("aws s3 sync . s3://b &") == ShellCommand(
        ("aws", "s3", "sync", ".", "s3://b"), None, ("background",)
    )


def test_windows_caret_continuation_stays_in_argv():
    cmd = parse("aws ec2 describe-instances ^\n    --instance-ids i-1234567890abcdef0")
    assert cmd.argv == ("aws", "ec2", "describe-instances", "^", "--instance-ids") + (
        "i-1234567890abcdef0",
    )
    assert cmd.skip is None


def test_slash_used_as_continuation_stays_in_argv():
    cmd = parse("aws ec2 describe-instances /\n    --instance-ids i-1234567890abcdef0")
    assert cmd.argv[3] == "/"
    assert cmd.skip is None


def test_angle_bracket_placeholder_is_a_literal_word():
    cmd = parse("aws x list --starting-token <next-token>")
    assert cmd == ShellCommand(("aws", "x", "list", "--starting-token", "<next-token>"), None, ())
    arn = parse("aws x --arn arn:aws:x:<region-ID>:<account-ID>:r/<name> --max-items 1")
    assert arn.argv == ("aws", "x", "--arn", "arn:aws:x:<region-ID>:<account-ID>:r/<name>") + (
        "--max-items",
        "1",
    )
    assert parse("""aws x --json '{"a": "<b>"}' "<c>" """).argv[-2:] == ('{"a": "<b>"}', "<c>")


def test_real_input_redirect_is_still_a_redirect():
    assert parse("aws x put < body.json") == ShellCommand(("aws", "x", "put"), None, ("redirect",))


def test_words_are_not_expanded():
    cmd = parse("aws s3 cp ~/a.txt s3://b/*.txt --tags {a,b}")
    assert cmd.argv == ("aws", "s3", "cp", "~/a.txt", "s3://b/*.txt", "--tags", "{a,b}")


def test_empty_block():
    assert parse("") == ShellCommand((), None, ())
    assert parse("  \n ") == ShellCommand((), None, ())


def test_fallback_splits_plain_text_that_bashlex_rejects():
    # ec2/create-fleet.rst idx 3 in the pilot data: JSON pasted after the command. To a
    # shell these braces are plain words, but bashlex raises on the "}".
    code = 'aws ec2 create-fleet --cli-input-json file://f.json { "A": [ { "B": 1 }, { "C": 2 } ] }'
    cmd = parse(code)
    assert cmd.skip is None
    assert cmd.argv[:5] == ("aws", "ec2", "create-fleet", "--cli-input-json", "file://f.json")
    assert cmd.argv[5:] == ("{", "A:", "[", "{", "B:", "1", "},", "{", "C:", "2", "}", "]", "}")


@pytest.mark.parametrize(
    "code",
    [
        "aws x --n $((1+2))",
        'aws x --n "$((1+2))"',
        "aws x --starting-token <next token>",
        "aws x | | y",
        "aws x )",
    ],
)
def test_fallback_skips_what_it_cannot_split_safely(code):
    cmd = parse(code)
    assert cmd.argv is None
    assert cmd.skip == "skipped_shell_features"


def test_fallback_rules():
    def fallback(text):
        return shell._fallback(text, shell._quoting(text))

    assert fallback("aws a 'b c' \"d|e\"") == ShellCommand(("aws", "a", "b c", "d|e"), None, ())
    assert fallback("aws a '$x `y`'").argv == ("aws", "a", "$x `y`")
    for text in ["aws a | b", "aws a > f", "aws a; b", "aws a & b", "aws (a)", "aws a < f"]:
        assert fallback(text) == ShellCommand(None, "skipped_shell_features", ())
    for text in ["aws $x", 'aws "$x"', "aws `x`", 'aws "\\$x"', "aws \\`x"]:
        assert fallback(text).skip == "skipped_shell_features"
    assert fallback("aws a <<EOF b EOF").features == ("heredoc",)
    assert fallback("aws a \\") == ShellCommand(None, "skipped_unparseable_quotes", ())


def test_parse_never_raises_when_bashlex_does(monkeypatch):
    def boom(text):
        raise NotImplementedError(text)

    monkeypatch.setattr(shell.bashlex, "parse", boom)
    assert parse("aws s3 ls 'a b'") == ShellCommand(("aws", "s3", "ls", "a b"), None, ())
    assert parse("aws s3 ls | sort") == ShellCommand(None, "skipped_shell_features", ())
    assert parse("aws s3 ls 'a") == ShellCommand(None, "skipped_unparseable_quotes", ())


@pytest.mark.parametrize(
    "code",
    ["#", "# only a comment", "time aws s3 ls", "aws a \\", "{", "}", "a=(1 2)", "|", "&&", "\x00"]
    + ["aws ${", "aws $(", "aws `", "! aws s3 ls", "f() { aws a; }", "[[ -f x ]] && aws a", "<>"],
)
def test_parse_never_raises_on_odd_input(code):
    cmd = parse(code)
    assert (cmd.argv is None) == (cmd.skip is not None)
    assert set(cmd.features) <= FEATURES


# --- console-style blocks: a `$ ` prompt ----------------------------------------------------


def test_a_prompt_is_dropped_and_the_output_under_it_is_not_part_of_the_command():
    code = "$ aws s3 ls s3://field-guide-archive\n2019-11-29 10:00:00   12 notes.txt\n"
    assert shell.parse(code).argv == ("aws", "s3", "ls", "s3://field-guide-archive")


def test_a_prompt_command_keeps_the_lines_its_backslashes_continue():
    code = "$ aws s3 cp a.txt s3://bucket/a.txt \\\n    --storage-class STANDARD_IA\nupload: a.txt"
    assert shell.parse(code).argv == (
        "aws", "s3", "cp", "a.txt", "s3://bucket/a.txt", "--storage-class", "STANDARD_IA",
    )  # fmt: skip


def test_only_the_first_command_of_a_console_block_is_kept():
    assert shell.parse("$ aws s3 ls\n$ aws s3 mb s3://x").argv == ("aws", "s3", "ls")


@pytest.mark.parametrize(
    "code",
    [
        "aws s3 ls",
        "aws s3 ls \\\n    --recursive",
        "aws s3 ls\n2019-11-29 bucket",  # no prompt: read as before, whatever follows
        "$aws s3 ls",
        "$",
        "",
        "echo $ aws",
    ],
)
def test_a_block_without_a_prompt_is_not_touched(code):
    assert shell.strip_prompt(code) == code


def test_a_variable_is_still_a_shell_feature_not_a_prompt():
    assert shell.parse("aws s3 ls $BUCKET").skip == shell.SKIP_FEATURES
    assert shell.parse("$ aws s3 ls $BUCKET").skip == shell.SKIP_FEATURES
