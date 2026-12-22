# SPDX-License-Identifier: GPL-3.0-or-later
import pathlib

import pytest

from exit_code import ExitCode
from tools import check_text

# What the Args check reports, restated to catch a wrong one.
NO_ARGS = "list every argument in an Args section"

PINNED_ACTION = "      - uses: actions/setup-python@" + "0" * 40 + " # v7.1.0"


def make_words(length: int) -> str:
    """Return words separated by spaces, `length` characters long.

    Args:
        length: How long the text is, in characters.
    """
    text = " ".join(["word"] * (length // 5 + 1))
    return text[:length].rstrip() + "x" * (length - len(text[:length].rstrip()))


def make_comment(
    length: int,
    indent: str = "",
) -> str:
    """Return a comment line, `length` characters long in all.

    Args:
        length: How long the line is, in characters, indentation included.
        indent: The spaces before the `#`.
    """
    return indent + "# " + make_words(length - len(indent) - 2)


def test_filled_comments_pass() -> None:
    source = f"{make_comment(78)}\n# end\n"
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_a_comment_line_ending_early_is_found() -> None:
    source = f"{make_comment(60)}\n# fits\n"
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [1]


def test_a_blank_comment_line_separates_notes() -> None:
    source = f"{make_comment(60)}\n#\n# A separate note.\n"
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_comment_blocks_at_different_depths_are_separate() -> None:
    source = f"{make_comment(60)}\n{make_comment(length=40, indent='    ')}\n"
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_comments_at_the_end_of_code_are_left_alone() -> None:
    source = "x = 1  # short\ny = 2  # short\n"
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_list_items_each_end_their_own_line() -> None:
    source = "# - one item\n# - another item\n"
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_a_list_item_continuing_early_is_found() -> None:
    source = "# - an item\n#   continued\n"
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [1]


def test_other_bullets_are_found_but_not_as_early_breaks() -> None:
    source = "# * one item\n# * another item\n# + a third\n"
    assert check_text.find_other_bullets(
        check_text.extract_python_regions(source),
    ) == [
        1,
        2,
        3,
    ]
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_other_bullets_in_a_docstring_are_found() -> None:
    source = '"""A list.\n\n* an item\n- a good item\n"""\n'
    assert check_text.find_other_bullets(
        check_text.extract_python_regions(source),
    ) == [3]


def test_a_star_without_a_space_isnt_a_bullet() -> None:
    source = '"""Take arguments.\n\n*args are passed on.\n"""\n'
    assert (
        check_text.find_other_bullets(check_text.extract_python_regions(source))
        == []
    )


def test_a_bullet_in_a_laid_out_example_is_left_alone() -> None:
    source = (
        '"""Show reST.\n'
        "\n"
        "For example::\n"
        "\n"
        "    * a reST bullet, shown as it is\n"
        '"""\n'
    )
    assert (
        check_text.find_other_bullets(check_text.extract_python_regions(source))
        == []
    )


def test_an_exception_in_a_laid_out_example_still_counts() -> None:
    # The tools obey it wherever it is, so it's reported even in an example.
    source = "# For example::\n#\n#   x = 1  # noqa\n"
    assert check_text.find_exception_comments(source) == [3]


def test_other_bullets_in_config_comments_are_found() -> None:
    source = "# * an item\nkey: value  # * not a list\n"
    assert check_text.find_other_bullets(
        check_text.extract_config_regions(source),
    ) == [1]


def test_needless_double_backticks_are_found() -> None:
    source = (
        '"""Return ``x``.\n'
        "\n"
        "Use `y`, or ``a`b``, which holds a backtick.\n"
        '"""\n'
        "# A ``comment``.\n"
        "z = 1  # and ``this``\n"
        "# A `good` one.\n"
    )
    assert check_text.find_double_backticks(
        check_text.extract_python_regions(source),
    ) == [
        1,
        5,
        6,
    ]


def test_needless_double_backticks_in_config_comments_are_found() -> None:
    source = "# Run ``ruff``.\n# Run `ruff`.\n"
    assert check_text.find_double_backticks(
        check_text.extract_config_regions(source),
    ) == [1]


@pytest.mark.parametrize(
    "line",
    [
        "a = 1  # noqa",  # ruff, for a line
        "a = 1  # noqa: E501",  # one of ruff's rules, for a line
        "# ruff: noqa",  # ruff, for the whole file
        "# ruff: noqa: E501",  # one of ruff's rules, for the whole file
        "a = 1  # type: ignore",  # type checkers, for a line
        "a = 1  # pyright: ignore[reportAssignmentType]",  # pyright, for a line
        "# pyright: basic",  # a weaker pyright, for the whole file
        "# pyright: reportUnusedCallResult=false",  # a rule, for the file
        "# pyright: strict",  # stricter, but a setting outside pyproject.toml
        "# fmt: off",  # the formatter, for a block
        "a = [1,2]  # fmt: skip",  # the formatter, for a line
        "# isort: skip",  # import sorting, for a line
        "a = 1  # NOQA",  # ruff reads it in any case
        "a = 1  # Noqa: E501",  # the same, for one rule
        "# flake8: noqa: F401",  # flake8's form, which ruff still obeys
        "# FMT: OFF",  # the formatter's, in capitals
    ],
)
def test_a_comment_that_switches_checks_off_is_found(line: str) -> None:
    assert check_text.find_exception_comments(f"{line}\n") == [1]


@pytest.mark.parametrize(
    "line",
    [
        "x: int = 1  # type: int",  # an old-style type comment, not ignore
        "# The format: off by one.",  # the words, but not a directive
    ],
)
def test_other_comments_with_similar_words_are_fine(line: str) -> None:
    assert check_text.find_exception_comments(f"{line}\n") == []


def test_the_same_words_outside_a_comment_are_fine() -> None:
    source = 'marker = "# noqa"  # a string, not a comment\n'
    assert check_text.find_exception_comments(source) == []


def test_an_exception_counts_only_at_a_comments_start() -> None:
    source = (
        "# noqa: E501, on a line of its own\n"
        "x = 1  # a note  # noqa\n"
        "# See ruff's noqa comments.\n"
    )
    assert check_text.find_exception_comments(source) == [1, 2]


def test_a_list_straight_after_text_is_found() -> None:
    source = '"""Summary.\n\nThe kinds:\n- one\n- two\n"""\n'
    assert check_text.find_lists_after_text(source) == [4]


def test_a_list_after_a_blank_line_passes() -> None:
    source = (
        '"""Summary.\n'
        "\n"
        "The kinds:\n"
        "\n"
        "- one, which goes on\n"
        "  under its bullet\n"
        "- two\n"
        "\n"
        "For example::\n"
        "\n"
        "    text\n"
        "- not a list after an example\n"
        '"""\n'
    )
    assert check_text.find_lists_after_text(source) == []


@pytest.mark.parametrize(
    ("body", "found"),
    [
        ("- outer\n\n  - inner\n\n- outer two\n", []),  # blank lines around
        ("- outer\n  - inner\n- outer two\n", [4]),  # nested straight after
        ("- outer\n\n  - inner\n\n  outer goes on\n- outer two\n", []),
        ("1. first\n\n   - detail\n2. second\n", []),  # numbered, then nested
    ],
)
def test_a_nested_list_needs_a_blank_line_before_it(
    body: str,
    found: list[int],
) -> None:
    source = f'"""Summary.\n\n{body}"""\n'
    assert check_text.find_lists_after_text(source) == found


def test_nested_lists_in_comments_wrap_by_their_own_items() -> None:
    source = (
        "# - an outer item\n"
        "#   - an inner item\n"
        "#     continued too early\n"
        "#   the outer item goes on\n"
        "# - another outer item\n"
    )
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [2]


def test_a_word_that_wouldnt_fit_is_fine() -> None:
    link = "https://example.com/" + "a" * 40
    source = f"{make_comment(60)}\n# {link}\n"
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_a_docstring_paragraph_ending_early_is_found() -> None:
    source = (
        "def f() -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Some words.\n"
        "    More words.\n"
        '    """\n'
    )
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [4]


def test_a_docstring_summary_ending_early_is_found() -> None:
    source = 'x = 1\n"""The value of x,\nfor a test."""\n'
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [2]


def test_text_after_a_double_colon_is_left_as_laid_out() -> None:
    source = (
        '"""An example.\n'
        "\n"
        "For example::\n"
        "\n"
        "    Error: missing <drive>.\n"
        "    usage: disc-badger eject <drive> [options]\n"
        '"""\n'
    )
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_section_entries_each_end_their_own_line() -> None:
    source = (
        "def f(a: int, b: int) -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Args:\n"
        "        a: One.\n"
        "        b: Two.\n"
        "\n"
        "    Raises:\n"
        "        ValueError: If a is 0.\n"
        "        KeyError: If b is 0.\n"
        '    """\n'
    )
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_a_section_entry_may_start_on_the_next_line() -> None:
    source = (
        "def f(a: int) -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Args:\n"
        "        a:\n"
        "            One.\n"
        '    """\n'
    )
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_a_dotted_name_may_stand_alone_in_raises() -> None:
    source = (
        "def f() -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Raises:\n"
        "        tokenize.TokenError:\n"
        "            If the file isn't valid Python.\n"
        '    """\n'
    )
    assert (
        check_text.find_early_breaks(check_text.extract_python_regions(source))
        == []
    )


def test_a_heading_in_a_comment_is_prose() -> None:
    source = "# Short.\n# Returns:\n"
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [1]


def test_a_section_entry_continuing_early_is_found() -> None:
    source = (
        "def f(a: int) -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Args:\n"
        "        a: One.\n"
        "            Continued.\n"
        '    """\n'
    )
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [5]


def test_a_returns_paragraph_ending_early_is_found() -> None:
    source = (
        "def f() -> int:\n"
        '    """Summary.\n'
        "\n"
        "    Returns:\n"
        "        One.\n"
        "        Continued.\n"
        '    """\n'
    )
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [5]


def test_text_after_a_section_is_a_paragraph_again() -> None:
    source = (
        '"""Summary.\n'
        "\n"
        "Attributes:\n"
        "    a: One.\n"
        "Some words.\n"
        "More words.\n"
        '"""\n'
    )
    assert check_text.find_early_breaks(
        check_text.extract_python_regions(source),
    ) == [5]


def test_a_one_line_returns_passes() -> None:
    source = (
        "def f() -> int:\n"
        '    """Summary.\n'
        "\n"
        "    Returns:\n"
        "        The count, as `x: y` gives it.\n"
        '    """\n'
    )
    assert check_text.find_long_returns(source) == []


@pytest.mark.parametrize(
    "section",
    [
        "    Returns:\n        One line.\n        And another.\n",
        "    Returns:\n        For example: one.\n",
        "    Yields:\n        One line.\n        And another.\n",
        "    Yields:\n        For example: one.\n",
    ],
)
def test_a_long_returns_or_one_with_a_colon_is_found(section: str) -> None:
    source = f'def f() -> int:\n    """Summary.\n\n{section}    """\n'
    assert check_text.find_long_returns(source) == [2]


def test_colons_in_the_sections_after_returns_dont_count() -> None:
    source = (
        "def f() -> int:\n"
        '    """Summary.\n'
        "\n"
        "    Returns:\n"
        "        The count.\n"
        "\n"
        "    Raises:\n"
        "        ValueError: If it's 0.\n"
        '    """\n'
    )
    assert check_text.find_long_returns(source) == []


def test_a_long_returns_is_found_in_a_method() -> None:
    source = (
        "class A:\n"
        "    def f(self) -> int:\n"
        '        """\n'
        "        Summary.\n"
        "\n"
        "        Returns:\n"
        "            One line.\n"
        "\n"
        "            And another.\n"
        '        """\n'
    )
    assert check_text.find_long_returns(source) == [3]


def test_a_documented_function_with_arguments_needs_args() -> None:
    source = (
        "def f(a: int) -> None:\n"
        '    """Summary."""\n'
        "def g(a: int) -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Args:\n"
        "        a: One.\n"
        '    """\n'
        "def h(a: int) -> None:\n"
        "    pass\n"
    )
    assert check_text.find_args_problems(source) == [(2, NO_ARGS)]


@pytest.mark.parametrize(
    "parameters",
    ["self", "cls", "_", "_unused"],
)
def test_some_parameters_need_no_args(parameters: str) -> None:
    source = f'def f({parameters}) -> None:\n    """Summary."""\n'
    assert check_text.find_args_problems(source) == []


@pytest.mark.parametrize(
    "parameters",
    [
        "*args: int",
        "**kwargs: int",
        "a: int, /",
        "*, a: int",
        "self, a: int",
    ],
)
def test_every_kind_of_parameter_needs_args(parameters: str) -> None:
    source = f'def f({parameters}) -> None:\n    """Summary."""\n'
    assert check_text.find_args_problems(source) == [(2, NO_ARGS)]


def test_nested_and_async_functions_need_args() -> None:
    source = (
        "def f() -> None:\n"
        '    """Summary."""\n'
        "    async def g(a: int) -> None:\n"
        '        """Summary."""\n'
    )
    assert check_text.find_args_problems(source) == [(4, NO_ARGS)]


def test_an_args_entry_that_isnt_an_argument_is_found() -> None:
    source = (
        "def f(a: int, *rest: int) -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Args:\n"
        "        a: One.\n"
        "        *rest: The others.\n"
        "        gone: Two.\n"
        '    """\n'
    )
    assert check_text.find_args_problems(source) == [
        (2, "the Args section lists gone, not an argument"),
    ]


def test_a_value_returned_needs_returns() -> None:
    source = (
        "def f() -> int:\n"
        '    """Count the things."""\n'
        "def g() -> int:\n"
        '    """Return the count."""\n'
        "def h() -> Iterator[int]:\n"
        '    """Yield each count."""\n'
        "def i() -> int:\n"
        '    """Count the things.\n'
        "\n"
        "    Returns:\n"
        "        The count.\n"
        '    """\n'
        "def j() -> Iterator[int]:\n"
        '    """Count the things.\n'
        "\n"
        "    Yields:\n"
        "        Each count.\n"
        '    """\n'
        "def k() -> int:\n"
        "    return 1\n"
        "async def m() -> tuple[None, int]:\n"
        '    """Count the things."""\n'
        'def n() -> "int":\n'
        '    """"""\n'
    )
    assert check_text.find_missing_returns(source) == [2, 22, 24]


@pytest.mark.parametrize(
    "definition",
    [
        "def f() -> None:",
        "def f():",
        "def f() -> NoReturn:",
        "def f() -> typing.Never:",
        "def f() -> Iterator[None]:",
        "def f() -> Generator[None, None, None]:",
        "@property\ndef f(self) -> int:",
        "@functools.cached_property\ndef f(self) -> int:",
        "@f.setter\ndef f(self, value: int) -> int:",
        "@f.deleter\ndef f(self) -> int:",
        "@cached_property\ndef f(self) -> int:",
        'def f() -> "None":',
        "async def f() -> AsyncIterator[None]:",
    ],
)
def test_some_functions_need_no_returns(definition: str) -> None:
    source = f'{definition}\n    """Count the things."""\n'
    assert check_text.find_missing_returns(source) == []


def test_each_public_attribute_is_listed() -> None:
    source = (
        "class A:\n"
        '    """Summary.\n'
        "\n"
        "    Attributes:\n"
        "        declared: One.\n"
        "        assigned: Two.\n"
        '    """\n'
        "    declared: int\n"
        "    _private: int\n"
        "    CONSTANT = 1\n"
        "    def __init__(self) -> None:\n"
        "        self.assigned = 2\n"
        "        self._hidden = 3\n"
    )
    assert check_text.find_attribute_problems(source) == []


def test_a_missing_or_wrong_attribute_is_found() -> None:
    source = (
        "class A:\n"
        '    """Summary.\n'
        "\n"
        "    Attributes:\n"
        "        gone: One.\n"
        '    """\n'
        "    def __init__(self) -> None:\n"
        "        self.assigned = 2\n"
    )
    assert check_text.find_attribute_problems(source) == [
        (2, "list the attribute assigned in an Attributes section"),
        (2, "the Attributes section lists gone, not an attribute"),
    ]


def test_every_kind_of_assignment_to_self_counts() -> None:
    source = (
        "class A:\n"
        '    """Summary."""\n'
        "    declared: int\n"
        "    def __init__(self) -> None:\n"
        "        self.declared = 1\n"
        "        self.typed: int = 1\n"
        "        self.first, (self.second, *self.rest) = 1, (2, 3)\n"
        "        self.chained = self.chain = 1\n"
        "    def other(self) -> None:\n"
        "        if True:\n"
        "            for self.looped in []:\n"
        "                pass\n"
        "        with open() as self.handle:\n"
        "            pass\n"
    )
    names = [
        "declared",
        "typed",
        "first",
        "second",
        "rest",
        "chained",
        "chain",
        "looped",
        "handle",
    ]
    assert check_text.find_attribute_problems(source) == sorted(
        (2, f"list the attribute {name} in an Attributes section")
        for name in names
    )


def test_a_class_defined_in_a_method_keeps_its_attributes() -> None:
    source = (
        "class A:\n"
        '    """Summary."""\n'
        "    def __init__(self) -> None:\n"
        "        class B:\n"
        '            """Summary."""\n'
        "            def __init__(self) -> None:\n"
        "                self.inner = 1\n"
    )
    assert check_text.find_attribute_problems(source) == [
        (5, "list the attribute inner in an Attributes section"),
    ]


def test_a_class_without_a_docstring_isnt_checked() -> None:
    source = (
        "class A:\n    def __init__(self) -> None:\n        self.assigned = 1\n"
    )
    assert check_text.find_attribute_problems(source) == []


def test_an_attributes_docstring_is_found() -> None:
    source = (
        "class A:\n"
        '    """Summary."""\n'
        "    declared: int\n"
        '    """One."""\n'
        "    CONSTANT = 1\n"
        '    """A constant."""\n'
        "    def __init__(self) -> None:\n"
        "        self.assigned = 2\n"
        '        """Two."""\n'
        "LIMIT = 3\n"
        '"""A constant."""\n'
    )
    assert check_text.find_attribute_docstrings(source) == [4, 9]


def test_a_nested_attributes_docstring_is_found() -> None:
    source = (
        "class A:\n"
        '    """Summary."""\n'
        "    def __init__(self) -> None:\n"
        "        if True:\n"
        "            self.assigned: int = 1\n"
        '            """One."""\n'
        "        else:\n"
        "            self.assigned += 1\n"
        '            """Two."""\n'
        "LIMIT: int = 3\n"
        '"""A constant."""\n'
        "ABSOLUTE = lambda value: value if value else -value\n"
        "try:\n"
        "    self.tried = 1\n"
        '    """Three."""\n'
        "except OSError:\n"
        "    self.caught = 1\n"
        '    """Four."""\n'
        "match value:\n"
        "    case _:\n"
        "        self.matched = 1\n"
        '        """Five."""\n'
        "while False:\n"
        "    pass\n"
        "else:\n"
        "    self.after = 1\n"
        '    """Six."""\n'
    )
    assert check_text.find_attribute_docstrings(source) == [
        6,
        9,
        15,
        18,
        22,
        27,
    ]


def test_filled_config_comments_pass() -> None:
    source = f"{make_comment(78)}\n# end\nkey: value\n"
    assert (
        check_text.find_early_breaks(check_text.extract_config_regions(source))
        == []
    )


def test_a_config_comment_ending_early_is_found() -> None:
    config_comment = make_comment(length=60, indent="  ")
    source = f"jobs:\n{config_comment}\n  # fits\n  key: value\n"
    assert check_text.find_early_breaks(
        check_text.extract_config_regions(source),
    ) == [2]


def test_config_comments_at_the_end_of_a_line_are_left_alone() -> None:
    source = 'ignore = [\n    "S101",  # short\n    "T201",  # short\n]\n'
    assert (
        check_text.find_early_breaks(check_text.extract_config_regions(source))
        == []
    )


@pytest.mark.parametrize(
    "line",
    [
        "key: " + "word " * 20,  # spaces throughout
        "# " + "word " * 15 + "x" * 8,  # only its last word crosses the limit
        "  run: " + "x" * 90,  # a long value after its key could move down
    ],
)
def test_a_line_that_could_wrap_is_too_long(line: str) -> None:
    assert check_text.find_long_lines(f"{line}\n") == [1]


@pytest.mark.parametrize(
    "line",
    [
        "x" * 80,  # exactly the limit
        "# https://example.com/" + "a" * 80,  # a link on a line of its own
        "  - https://example.com/" + "a" * 80,  # the same, as a list item
        PINNED_ACTION,  # Dependabot keeps its version comment on the line
    ],
)
def test_a_line_that_cant_wrap_may_run_over(line: str) -> None:
    assert check_text.find_long_lines(f"{line}\n") == []


def test_a_pinned_action_must_fit_before_its_comment() -> None:
    line = "      - uses: actions/setup-python@" + "0" * 50 + " # v7.1.0"
    assert check_text.find_long_lines(f"{line}\n") == [1]


def test_a_run_checks_each_kind_of_file(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Of the checks here, settings files get their comments checked, other text
    # files only their line lengths, and binary files nothing.
    early = f"{make_comment(60)}\n# fits\n"
    for name in ["ci.yml", "settings.toml", ".gitignore", "notes.txt"]:
        _ = (tmp_path / name).write_text(early, encoding="utf-8")
    long = "word " * 20 + "\n"
    _ = (tmp_path / "README.md").write_text(long, encoding="utf-8")
    _ = (tmp_path / "logo.png").write_bytes(b"\x89PNG\0" + long.encode())
    assert check_text.main([str(tmp_path)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    assert "ci.yml:1: the next word fits" in out
    assert "settings.toml:1: the next word fits" in out
    assert ".gitignore:1: the next word fits" in out
    assert "notes.txt" not in out
    assert "README.md:1: this line runs past" in out
    assert "logo.png" not in out


def test_prose_that_isnt_ascii_is_found() -> None:
    source = (
        '"""Wait\u2026 then go.\n'
        "\n"
        "Laid out::\n"
        "\n"
        "    \u201cquoted\u201d\n"
        '"""\n'
        "# caf\u00e9\n"
        "NAME = 'caf\u00e9'  # na\u00efve\n"
        "NAMED = 1  # cafe, with an acute accent on the e\n"
    )
    regions = check_text.extract_python_regions(source)
    assert check_text.find_non_ascii_prose(regions) == [1, 5, 7, 8]


def test_markdown_and_settings_files_must_be_ascii_throughout(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Strings in Python and lines of other text files aren't prose; a Python
    # file's comments are.
    text = 'name = "caf\u00e9"\n'
    for name in ["notes.md", "settings.toml", ".gitignore", "notes.txt"]:
        _ = (tmp_path / name).write_text(text, encoding="utf-8")
    _ = (tmp_path / "code.py").write_text(
        f"{text}# caf\u00e9\n",
        encoding="utf-8",
    )
    assert check_text.main([str(tmp_path)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    assert "notes.md:1: write prose in ASCII" in out
    assert "settings.toml:1: write prose in ASCII" in out
    assert ".gitignore:1: write prose in ASCII" in out
    assert "notes.txt" not in out
    assert "code.py:1:" not in out
    assert "code.py:2: write prose in ASCII" in out


def test_each_line_that_isnt_ascii_is_found() -> None:
    assert check_text.find_non_ascii_lines("fine\ncaf\u00e9\nfine\n") == [2]


@pytest.mark.parametrize(
    "character",
    ["\x00", "\t", "\x0b", "\x0c", "\x1b", "\x1f", "\x7f", "\x85", "\x9b"],
)
def test_each_line_with_a_control_character_is_found(character: str) -> None:
    source = f"fine\na{character}b\nfine\n"
    assert check_text.find_control_character_lines(source) == [2]


def test_printable_ascii_holds_no_control_character() -> None:
    printable = "".join(map(chr, range(ord(" "), ord("~") + 1)))
    assert check_text.find_control_character_lines(f"{printable}\n") == []


def test_a_control_character_is_found_in_every_text_file(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    # A string in code is checked too: one that needs a control character writes
    # it as an escape. So is code that isn't valid Python. Line ends, carriage
    # returns too, aren't reported.
    texts = {
        "notes.txt": "a\tb\n",
        "notes.md": "a\tb\n",
        "settings.toml": "# a\tb\n",
        "code.py": 'x = "a\tb"\n',
        "broken.py": "def f(:\tx = 1\n",
        "fine.md": "fine\r\nfine\rfine\n",
    }
    for name, text in texts.items():
        _ = (tmp_path / name).write_bytes(text.encode())
    assert check_text.main([str(tmp_path)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    for name in ("notes.txt", "notes.md", "settings.toml", "code.py"):
        assert f"{name}:1: replace each control character" in out
    assert "broken.py:1: replace each control character" in out
    assert "fine.md" not in out


@pytest.mark.parametrize(
    ("separator", "found"),
    [
        ("\u2028", [1, 2]),
        ("\u2029", [1, 2]),
        ("\x85", [1, 2]),
        ("\x0b", [2]),
        ("\x0c", [2]),
        ("\x1c", [2]),
    ],
)
def test_only_newlines_end_lines(
    separator: str,
    found: list[int],
) -> None:
    # Python ends lines only at newlines; splitting at another character would
    # number every line after it wrong. The line holding a separator that isn't
    # ASCII is reported too, except in a string in code.
    text = f"a{separator}b\ncaf\u00e9\n"
    assert check_text.find_non_ascii_lines(text) == found
    regions = check_text.extract_python_regions(
        f'x = "a{separator}b"\n# caf\u00e9\n',
    )
    assert check_text.find_non_ascii_prose(regions) == [2]
    regions = check_text.extract_python_regions(
        f'"""A{separator}b."""\n# caf\u00e9\n',
    )
    assert check_text.find_non_ascii_prose(regions) == found
    regions = check_text.extract_config_regions(
        f"# a{separator}b\n# caf\u00e9\n",
    )
    assert check_text.find_non_ascii_prose(regions) == found
    assert check_text.find_long_lines(f"a{separator}b\n{'word ' * 20}\n") == [2]

    # A heading after the separator is on the same line, so isn't a heading.
    source = (
        "def f() -> int:\n"
        f'    """Count the things.{separator}Returns:\n'
        "        The count.\n"
        '    """\n'
    )
    assert check_text.find_missing_returns(source) == [2]


@pytest.mark.parametrize(
    ("source", "number"),
    [
        ("# a\u2028b\n", 1),
        ("# ab\u00a0\n", 1),
        ("#\u2028ab\n", 1),
        ("# ab\u3000\n", 1),
        ("x = 1  # ab\u2029\n", 1),
        ('"""Ab.\u2028"""\n', 1),
        ('"""\u00a0Ab."""\n', 1),
        ('"""\x85Ab.\n"""\n', 1),
        ('"""Ab.\u00a0\n"""\n', 1),
        ('"""Ab.\n\u00a0Cd.\n"""\n', 2),
    ],
)
def test_whitespace_that_isnt_ascii_is_found_in_prose(
    source: str,
    number: int,
) -> None:
    # Find it even at the start or end of a comment's or docstring's line, where
    # ASCII whitespace is trimmed.
    regions = check_text.extract_python_regions(source)
    assert check_text.find_non_ascii_prose(regions) == [number]


@pytest.mark.parametrize(
    ("name", "text"),
    [
        ("notes.py", "# Ab.\n# \u00a0\n"),
        ("notes.py", '"""Ab.\n\u00a0\n"""\n'),
        ("notes.toml", "# Ab.\n# \u00a0\n"),
    ],
)
def test_a_line_of_whitespace_that_isnt_ascii_is_found(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    name: str,
    text: str,
) -> None:
    # A line holding only such whitespace is prose, not a blank line.
    path = tmp_path / name
    _ = path.write_bytes(text.encode())
    assert check_text.main([str(path)]) == ExitCode.PROBLEMS
    assert f"{name}:2: write prose in ASCII" in capsys.readouterr().out


@pytest.mark.parametrize(
    "endings",
    [
        ("\n", "\n", "\n"),
        ("\r\n", "\r\n", "\r\n"),
        ("\r", "\r", "\r"),
        ("\r", "\r\n", "\n"),
    ],
)
@pytest.mark.parametrize(
    ("name", "lines"),
    [
        ("notes.md", ("fine", "fine", "caf\u00e9")),
        ("notes.py", ("x = 1", "# fine", "# caf\u00e9")),
    ],
)
def test_every_line_ending_ends_a_line(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
    endings: tuple[str, str, str],
    name: str,
    lines: tuple[str, str, str],
) -> None:
    # A carriage return and newline, a lone carriage return, and a mix of them
    # each end a line, as they do in Python, Markdown, and YAML.
    text = "".join(
        line + ending for line, ending in zip(lines, endings, strict=True)
    )
    path = tmp_path / name
    _ = path.write_bytes(text.encode())
    assert check_text.main([str(path)]) == ExitCode.PROBLEMS
    assert f"{name}:3: write prose in ASCII" in capsys.readouterr().out


def test_a_file_that_isnt_utf_8_is_reported(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    latin_1 = tmp_path / "notes.txt"
    _ = latin_1.write_bytes("café\n".encode("latin-1"))
    assert check_text.main([str(latin_1)]) == ExitCode.PROBLEMS
    assert "isn't UTF-8 text" in capsys.readouterr().out


def test_a_run_reports_each_early_line(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    good = tmp_path / "good.py"
    bad = tmp_path / "bad.py"
    _ = good.write_text("# fine\n", encoding="utf-8")
    _ = bad.write_text(f"{make_comment(60)}\n# fits\n", encoding="utf-8")
    assert check_text.main([str(tmp_path)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    assert "bad.py:1:" in out
    assert "good.py" not in out
    assert check_text.main([str(good)]) == ExitCode.OK


def test_a_run_reports_each_kind_of_docstring_problem(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    source = (
        "def f(a: int) -> int:\n"
        '    """Count the things."""\n'
        "def g() -> None:\n"
        '    """Summary.\n'
        "\n"
        "    Returns:\n"
        "        One line.\n"
        "        And another.\n"
        '    """\n'
        "class A:\n"
        '    """Summary."""\n'
        "    declared: int\n"
        '    """One."""\n'
    )
    path = tmp_path / "bad.py"
    _ = path.write_text(source, encoding="utf-8")
    assert check_text.main([str(path)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    # The messages are restated, to catch a wrong one.
    assert f"bad.py:2: {NO_ARGS}" in out
    assert 'bad.py:2: start the summary with "Return" or "Yield"' in out
    assert "bad.py:4: keep Returns and Yields to one line" in out
    assert "bad.py:11: list the attribute declared" in out
    assert "bad.py:13: describe this attribute" in out


def test_a_byte_order_mark_is_reported_and_the_rest_still_checked(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marked = tmp_path / "marked.py"
    early = f"{make_comment(60)}\n# fits\n"
    _ = marked.write_bytes(("\ufeff" + early).encode())
    assert check_text.main([str(marked)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    assert "marked.py:1: this file starts with a byte-order mark" in out
    assert "marked.py:1: the next word fits" in out


def test_a_byte_order_mark_isnt_also_reported_as_not_ascii(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    marked = tmp_path / "marked.md"
    _ = marked.write_bytes("\ufeffText.\n".encode())
    assert check_text.main([str(marked)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    assert "marked.md:1: this file starts with a byte-order mark" in out
    assert "ASCII" not in out


def test_invalid_python_is_reported_and_the_next_file_still_checked(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _ = (tmp_path / "a_broken.py").write_text(
        "x = 1\ndef (:\n",
        encoding="utf-8",
    )
    _ = (tmp_path / "b_next.py").write_text(
        f"{make_comment(60)}\n# fits\n",
        encoding="utf-8",
    )
    assert check_text.main([str(tmp_path)]) == ExitCode.PROBLEMS
    out = capsys.readouterr().out
    assert "a_broken.py:2: this isn't valid Python" in out
    assert "b_next.py:1: the next word fits" in out


def test_an_unfinished_string_is_reported_as_invalid_python(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    unfinished = tmp_path / "unfinished.py"
    _ = unfinished.write_text('x = """never closed\n', encoding="utf-8")
    assert check_text.main([str(unfinished)]) == ExitCode.PROBLEMS
    assert "this isn't valid Python" in capsys.readouterr().out


def test_utf_16_text_is_reported_rather_than_skipped(
    tmp_path: pathlib.Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    utf_16 = tmp_path / "notes.txt"
    _ = utf_16.write_text("Some notes.\n", encoding="utf-16")
    assert check_text.main([str(utf_16)]) == ExitCode.PROBLEMS
    assert "isn't UTF-8 text" in capsys.readouterr().out


def test_no_paths_prints_the_usage(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert check_text.main([]) == ExitCode.USAGE
    assert capsys.readouterr().out.startswith("usage:")
