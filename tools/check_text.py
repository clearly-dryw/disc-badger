# SPDX-License-Identifier: GPL-3.0-or-later
"""Check the text that ruff leaves alone, by the rules in STYLE.md.

Run as `python tools/check_text.py PATH ...` to check the files under the given
paths. It prints each line that breaks a rule, and why, and exits with 1 if any
do.
"""

# Most checks read prose: comment blocks and docstrings in Python files, and `#`
# comment blocks in settings files (CONFIG_SUFFIXES and CONFIG_NAMES). The
# long-line check reads every line of every other text file; ruff checks
# Python's. The ASCII check also reads every line of Markdown and settings
# files, and the control-character check every line of every text file. Which
# lines are prose, and which belong together, follows the conventions in
# STYLE.md, so the answer is never a guess:
#
# - A paragraph is consecutive lines of a comment block or a docstring. A blank
#   line, or a blank `#` line, ends it.
# - A list item starts with a bullet or a number and full stop, such as `1. `;
#   the lines continuing it are indented under its text.
# - A line ending in `::` introduces text laid out on purpose: the indented
#   lines after it are left as they are.
# - A docstring section's heading, such as `Args:`, stands alone. In Args,
#   Attributes, and Raises, each entry starts 4 columns in from the heading, and
#   continues 4 columns further in, on the name's line or the next; Returns and
#   Yields hold one line, 4 columns in.
# - Comments at the end of a line of code aren't prose paragraphs.
#
# A prose line may end only where the next word wouldn't fit within
# LINE_MAX_CHARS. Each other rule is explained beside the code that checks it.

import ast
import codecs
import io
import itertools
import pathlib
import re
import string
import sys
import tokenize
from collections.abc import Iterator
from dataclasses import dataclass, replace

from exit_code import ExitCode

LINE_MAX_CHARS = 80
"""The longest a line may be, in characters."""

# The whitespace around a line of prose, and between its words: ASCII's alone.
# `str.strip` and `str.split` also take Unicode's, such as a no-break space,
# which the ASCII check would then never read, or a line would seem to hold no
# word at all.
_ASCII_WHITESPACE = string.whitespace
_ASCII_WHITESPACE_RUN = re.compile(f"[{re.escape(_ASCII_WHITESPACE)}]+")

# A docstring section's heading, from Google's style guide, which STYLE.md
# follows. In the entry sections, each entry is a name, a colon, and its
# description; in Raises, the name may hold dots, as `tokenize.TokenError` does.
_SECTION_HEADING = re.compile(r"(Args|Attributes|Raises|Returns|Yields):")
_ENTRY_SECTIONS = frozenset({"Args", "Attributes", "Raises"})
_SECTION_INDENT_COLUMNS = 4
_ENTRY_NAME = re.compile(r"(\*{0,2}[\w.]+):(\s|$)")

# What each check reports about a line.
_MESSAGE_EARLY_BREAK = (
    f"the next word fits on this line; fill it up to {LINE_MAX_CHARS} columns"
)
_MESSAGE_LONG_LINE = f"this line runs past {LINE_MAX_CHARS} columns; wrap it"
_MESSAGE_OTHER_BULLET = 'lists use "- " for bullets'
_MESSAGE_DOUBLE_BACKTICKS = "put code in single backticks: `code`"
_MESSAGE_NOT_ASCII = (
    "write prose in ASCII: three dots, straight quotes, and hyphens; name any "
    'other character in words, such as "an Eszett"'
)
_MESSAGE_CONTROL_CHARACTER = (
    "replace each control character, such as a tab: indent with spaces, and "
    'write one a string needs as an escape, such as "\\t"'
)
_MESSAGE_LIST_AFTER_TEXT = "leave a blank line before a list in a docstring"
_MESSAGE_BYTE_ORDER_MARK = (
    "this file starts with a byte-order mark; save it as UTF-8 without one"
)
_MESSAGE_NO_ARGS = "list every argument in an Args section"
_MESSAGE_NO_RETURNS = (
    'start the summary with "Return" or "Yield", or add a Returns or Yields '
    "section"
)
_MESSAGE_LONG_RETURNS = (
    "keep Returns and Yields to one line, without a colon; put more in the "
    "description"
)
_MESSAGE_ATTRIBUTE_DOCSTRING = (
    "describe this attribute in its class's Attributes section instead"
)
_MESSAGE_EXCEPTION_COMMENT = (
    "move this exception to pyproject.toml, for a whole file or directory, "
    "with a reason"
)


################################################################################
# Extracting prose
################################################################################


@dataclass(frozen=True)
class Line:
    """One physical line holding prose.

    Attributes:
        number: The line number, from 1.
        length: The physical line's length, without trailing ASCII whitespace.
        column: Where its text starts; for a docstring's first line, the column
            of the opening quotes, so it lines up with the lines after it.
        text: The prose itself, without comment markers or quotes.
        in_docstring: Whether it's in a docstring, rather than a comment.
    """

    number: int
    length: int
    column: int
    text: str
    in_docstring: bool = False


def _split_lines(text: str) -> list[str]:
    """Return a text's lines, split only at newlines.

    Args:
        text: The text, its lines separated by newlines.
    """
    # Split as Python's parser does, so line numbers match those `ast`,
    # `tokenize`, and editors give. `str.splitlines` also splits at other
    # characters, such as Unicode's line separator, which would then vanish
    # unchecked, and every line after one would be numbered wrong.
    lines = text.split("\n")

    # The last newline ends the last line, rather than starting another.
    if lines[-1] == "":
        del lines[-1]
    return lines


def _extract_comment(
    line: str,
    number: int,
    column: int,
) -> Line:
    """Return the prose of the comment that starts at `column` of a line.

    Args:
        line: The line.
        number: The line's number, from 1.
        column: Where the comment's `#` is.
    """
    text = line[column + 1 :]
    return Line(
        number=number,
        length=len(line.rstrip(_ASCII_WHITESPACE)),
        column=column + 1 + len(text) - len(text.lstrip(_ASCII_WHITESPACE)),
        text=text.strip(_ASCII_WHITESPACE),
    )


def _group_comment_blocks(
    lines: list[str],
    starts: list[tuple[int, int]],
) -> Iterator[list[Line]]:
    """Group whole-line comments, by line number and column, into blocks.

    A block is comments on consecutive lines, starting in the same column.
    Comments at the end of a line of code are left out.

    Args:
        lines: The file's lines.
        starts: Where each comment starts, in order: its line number, from 1,
            and the column of its `#`.

    Yields:
        Each block of comments.
    """
    block: list[Line] = []
    block_column = -1
    last_number = 0
    for number, column in starts:
        line = lines[number - 1]
        if line[:column].strip():
            continue  # a comment at the end of a line of code
        if block and (number != last_number + 1 or column != block_column):
            yield block
            block = []
        block.append(_extract_comment(line=line, number=number, column=column))
        block_column = column
        last_number = number
    if block:
        yield block


def _extract_comment_regions(source: str) -> list[list[Line]]:
    """Return a Python file's comments: each block, and each end-of-line one.

    Args:
        source: The file's text.

    Raises:
        SyntaxError: If the file isn't valid Python.
        tokenize.TokenError: If the file isn't valid Python.
    """
    lines = _split_lines(source)
    tokens = tokenize.generate_tokens(io.StringIO(source).readline)
    starts = [token.start for token in tokens if token.type == tokenize.COMMENT]
    at_end = [
        [_extract_comment(line=lines[number - 1], number=number, column=column)]
        for number, column in starts
        if lines[number - 1][:column].strip()
    ]
    return [*_group_comment_blocks(lines=lines, starts=starts), *at_end]


def _is_string(statement: ast.stmt) -> bool:
    """Return whether a statement is a string on its own, as a docstring.

    Args:
        statement: The statement.
    """
    return (
        isinstance(statement, ast.Expr)
        and isinstance(statement.value, ast.Constant)
        and isinstance(statement.value.value, str)
    )


def _extract_docstring(
    lines: list[str],
    statement: ast.stmt,
) -> list[Line]:
    """Return a docstring's lines, without its quotes.

    Args:
        lines: The file's lines.
        statement: The docstring's statement.
    """
    end = statement.end_lineno or statement.lineno
    found: list[Line] = []
    for number in range(statement.lineno, end + 1):
        raw = lines[number - 1]
        column = len(raw) - len(raw.lstrip(_ASCII_WHITESPACE))
        text = raw.strip(_ASCII_WHITESPACE)
        if number == statement.lineno:
            text = re.sub(r'^[rRbBuU]*("""|\'\'\')', "", text)
        text = re.sub(r'("""|\'\'\')$', "", text).strip(_ASCII_WHITESPACE)
        found.append(
            Line(
                number=number,
                length=len(raw.rstrip(_ASCII_WHITESPACE)),
                column=column,
                text=text,
                in_docstring=True,
            ),
        )
    return found


def _extract_docstrings(source: str) -> Iterator[list[Line]]:
    """Yield each docstring's lines, one list per docstring.

    Args:
        source: A Python file's text.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    lines = _split_lines(source)
    for node in ast.walk(ast.parse(source)):
        if not isinstance(
            node,
            ast.Module | ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef,
        ):
            continue
        for index, statement in enumerate(node.body):
            follows_assignment = index > 0 and isinstance(
                node.body[index - 1],
                ast.Assign | ast.AnnAssign,
            )
            if (index == 0 or follows_assignment) and _is_string(statement):
                yield _extract_docstring(lines=lines, statement=statement)


def extract_python_regions(source: str) -> list[list[Line]]:
    """Return a Python file's prose: its comments, then its docstrings.

    A block of whole-line comments is one region, and so is each comment at the
    end of a line of code.

    Args:
        source: The file's text.

    Raises:
        SyntaxError: If the file isn't valid Python.
        tokenize.TokenError: If the file isn't valid Python.
    """
    return [*_extract_comment_regions(source), *_extract_docstrings(source)]


def extract_config_regions(source: str) -> list[list[Line]]:
    """Return a settings file's prose: its blocks of whole-line comments.

    Args:
        source: The file's text.
    """
    # Take each line whose text starts with # as a comment. In a YAML block of
    # text, such as a step's shell commands, it's a shell comment: prose too.
    lines = _split_lines(source)
    starts = [
        (number, len(line) - len(line.lstrip()))
        for number, line in enumerate(lines, start=1)
        if line.lstrip().startswith("#")
    ]
    return list(_group_comment_blocks(lines=lines, starts=starts))


################################################################################
# Checks of lines and prose
################################################################################

# A list item, by its bullet or number. Only "- " is the bullet STYLE.md allows,
# but "* " and "+ " still start an item, so a list using them is reported for
# its bullets alone.
_LIST_ITEM = re.compile(r"([-*+] |\d+\. )")
_OTHER_BULLET = re.compile(r"^[*+] ")

# Code goes in single backticks everywhere. Double backticks are only for code
# that holds a backtick itself, which single ones can't enclose.
_DOUBLE_BACKTICKS = re.compile(r"``[^`]+``")

# Prose is written in ASCII, the characters anyone can type on an ordinary
# keyboard. An example that needs another character names it in words: "an
# Eszett". Strings in code aren't prose, so aren't checked.
_NOT_ASCII = re.compile(r"[^\x00-\x7f]")

# Text holds no control characters but line ends, ASCII's or Unicode's: they're
# invisible, or look like spaces, as a tab or a form feed does, and some rewrite
# the terminal. A string that needs one writes it as an escape, such as `"\t"`.
# A carriage return has become a newline by the time a file is checked.
_CONTROL_CHARACTER = re.compile(r"[\x00-\x09\x0b-\x1f\x7f-\x9f]")

# A comment that switches checks off, for a line, a block, or a whole file,
# whichever tool reads it: ruff, its formatter, pyright, or another type
# checker. Exceptions go in pyproject.toml instead, for a whole file or
# directory, with a reason, where reviewers see every exception in one place. A
# comment counts at its start or after another `#`, in capitals too, as ruff
# reads them either way. Any `ruff:`, `flake8:`, or `pyright:` comment counts,
# even one that makes checks stricter, as its settings belong in pyproject.toml
# too; ruff still obeys comments meant for flake8, the tool it replaces.
_EXCEPTION_COMMENT = re.compile(
    r"(^|#)\s*(noqa|ruff:|flake8:|pyright:|type:\s*ignore"
    r"|fmt:\s*(off|on|skip)|isort:\s*(off|on|skip))",
    re.IGNORECASE,
)

# Where a line's text starts: after its indentation, any comment marker, and any
# list bullet or number.
_TEXT_START = re.compile(r"\s*(#+\s*)?([-*+]\s+|\d+\.\s+)?")

# A GitHub action pinned to a full commit, as Dependabot keeps it: the version
# goes in a comment on the same line, where Dependabot updates it, so that
# comment may run past the limit.
_PINNED_ACTION = re.compile(r"\s*(- )?uses: \S+@[0-9a-f]{40} # \S+")


def _is_pinned_action(line: str) -> bool:
    """Return whether a line pins an action, and fits up to its comment.

    Args:
        line: The line, without trailing spaces.
    """
    return (
        _PINNED_ACTION.fullmatch(line) is not None
        and len(line.split(" #", 1)[0]) <= LINE_MAX_CHARS
    )


def _could_wrap(line: str) -> bool:
    """Return whether a line runs past LINE_MAX_CHARS, though it could wrap.

    Args:
        line: The line, without trailing spaces.
    """
    if len(line) <= LINE_MAX_CHARS or _is_pinned_action(line):
        return False
    # Find where the word holding the first column past the limit starts, and
    # where the line's text starts.
    crossing = line.rfind(" ", 0, LINE_MAX_CHARS + 1) + 1
    text = _TEXT_START.match(line)
    return crossing > (text.end() if text else 0)


def _blank_laid_out_text(lines: list[Line]) -> Iterator[Line]:
    """Yield a region's lines, blanking the text laid out after a "::" line.

    Args:
        lines: The region's lines.
    """
    laid_out_below = -1  # the column of a "::" line's text, while it applies
    for line in lines:
        if laid_out_below >= 0:
            if not line.text or line.column > laid_out_below:
                yield replace(line, text="")
                continue
            laid_out_below = -1
        yield line
        if line.text.endswith("::"):
            laid_out_below = line.column


def _find_matching_prose_lines(
    regions: list[list[Line]],
    pattern: re.Pattern[str],
) -> list[int]:
    """Return the numbers of the prose lines the pattern finds a match in.

    Args:
        regions: The regions to search, each a list of lines.
        pattern: What to search each line's prose for.
    """
    return sorted(
        line.number
        for region in regions
        for line in _blank_laid_out_text(region)
        if pattern.search(line.text)
    )


def _find_matching_lines(
    source: str,
    pattern: re.Pattern[str],
) -> list[int]:
    """Return the numbers of the lines the pattern finds a match in.

    Args:
        source: The text to search.
        pattern: What to search each line for.
    """
    return [
        number
        for number, line in enumerate(_split_lines(source), start=1)
        if pattern.search(line)
    ]


def _close_items(
    items: list[tuple[int, int]],
    column: int,
) -> bool:
    """Close the open items that a line starting at `column` isn't inside.

    Args:
        items: The open list items, outermost first: where each one's bullet and
            text start. The items closed are removed from it.
        column: Where the line's text starts.

    Returns:
        Whether the line is the next item of a list, starting where one did.
    """
    next_item = False
    while items and column < items[-1][1]:
        bullet_column, _ = items.pop()
        next_item = next_item or bullet_column == column
    return next_item


def _find_lists_after_text_in_docstring(region: list[Line]) -> Iterator[int]:
    """Yield the lines of a docstring that start a list straight after text.

    Args:
        region: The docstring's lines.
    """
    # The open list items, outermost first: where each one's bullet and text
    # start. A line belongs to every item whose text it's indented under; blank
    # lines don't end an item, which may hold paragraphs.
    items: list[tuple[int, int]] = []
    after_blank = True
    for line in _blank_laid_out_text(region):
        if not line.text:
            after_blank = True
            continue
        next_item = _close_items(items=items, column=line.column)
        item = _LIST_ITEM.match(line.text)
        if item and not next_item and not after_blank:
            yield line.number
        if item:
            items.append((line.column, line.column + item.end()))
        after_blank = False


def _find_early_breaks_in_group(group: list[Line]) -> Iterator[int]:
    """Yield the lines of one paragraph or list item that end early.

    Args:
        group: The paragraph's or list item's lines.
    """
    for line, after in itertools.pairwise(group):
        next_word = _ASCII_WHITESPACE_RUN.split(after.text, maxsplit=1)[0]
        if line.length + 1 + len(next_word) <= LINE_MAX_CHARS:
            yield line.number


def _find_early_breaks_in_region(lines: list[Line]) -> Iterator[int]:
    """Yield the lines of one comment block or docstring that end early.

    Args:
        lines: The region's lines.
    """
    group: list[Line] = []
    text_column = 0
    entry_column = -1  # in an entry section: where its entries start
    for line in _blank_laid_out_text(lines):
        # A section's heading stands alone. A heading, or a line left of a
        # section's entries, ends the section.
        heading = (
            _SECTION_HEADING.fullmatch(line.text) if line.in_docstring else None
        )
        if heading or (line.text and line.column < entry_column):
            entry_column = -1
        if heading:
            yield from _find_early_breaks_in_group(group)
            group = []
            if heading.group(1) in _ENTRY_SECTIONS:
                entry_column = line.column + _SECTION_INDENT_COLUMNS
            continue

        # Each list item, and each entry, starts a group of its own, which the
        # lines indented under its text continue.
        item = _LIST_ITEM.match(line.text)
        entry = line.column == entry_column
        joins_group = (
            bool(group)
            and bool(line.text)
            and not item
            and not entry
            and line.column == text_column
        )
        if not joins_group:
            yield from _find_early_breaks_in_group(group)
            group = []
            text_column = (
                line.column
                + (item.end() if item else 0)
                + (_SECTION_INDENT_COLUMNS if entry else 0)
            )
        if line.text:
            group.append(line)
        # A "::" line ends its paragraph, even if the next line isn't indented,
        # and an entry's name alone ends its line, as its description may start
        # on the next.
        if line.text.endswith("::") or (
            entry and _ENTRY_NAME.fullmatch(line.text)
        ):
            yield from _find_early_breaks_in_group(group)
            group = []
    yield from _find_early_breaks_in_group(group)


def find_early_breaks(regions: list[list[Line]]) -> list[int]:
    """Return the numbers of the lines that end before they need to.

    Args:
        regions: The prose to check, as regions of lines.
    """
    return sorted(
        number
        for region in regions
        for number in _find_early_breaks_in_region(region)
    )


def find_other_bullets(regions: list[list[Line]]) -> list[int]:
    """Return the numbers of the list items whose bullet isn't `- `.

    Args:
        regions: The prose to check, as regions of lines.
    """
    return _find_matching_prose_lines(regions=regions, pattern=_OTHER_BULLET)


def find_double_backticks(regions: list[list[Line]]) -> list[int]:
    """Return the numbers of the lines with needless double backticks.

    Args:
        regions: The prose to check, as regions of lines.
    """
    return _find_matching_prose_lines(
        regions=regions,
        pattern=_DOUBLE_BACKTICKS,
    )


def find_non_ascii_prose(regions: list[list[Line]]) -> list[int]:
    """Return the numbers of the prose lines with characters that aren't ASCII.

    Args:
        regions: The prose to check, as regions of lines.
    """
    # Read every line, examples laid out after "::" too: they're prose as well.
    return sorted(
        line.number
        for region in regions
        for line in region
        if _NOT_ASCII.search(line.text)
    )


def find_non_ascii_lines(source: str) -> list[int]:
    """Return the lines with characters that aren't ASCII.

    Args:
        source: The text of a file that's prose throughout.
    """
    return _find_matching_lines(source=source, pattern=_NOT_ASCII)


def find_control_character_lines(source: str) -> list[int]:
    """Return the lines with control characters other than line ends.

    Args:
        source: The text of any file, each line ended by a newline.
    """
    return _find_matching_lines(source=source, pattern=_CONTROL_CHARACTER)


def find_exception_comments(source: str) -> list[int]:
    """Return the numbers of the lines whose comments switch a check off.

    Args:
        source: A Python file's text.

    Raises:
        SyntaxError: If the file isn't valid Python.
        tokenize.TokenError: If the file isn't valid Python.
    """
    # Read every comment line, examples too: the tools obey an exception
    # wherever it is.
    return sorted(
        line.number
        for region in _extract_comment_regions(source)
        for line in region
        if _EXCEPTION_COMMENT.search(line.text)
    )


def find_lists_after_text(source: str) -> list[int]:
    """Return the docstring lines that start a list straight after text.

    A nested list starts a list too, so it needs a blank line before it.

    Args:
        source: A Python file's text.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    # Docstrings are reStructuredText, which Sphinx reads, and reST runs a list
    # into the paragraph before it unless a blank line separates them.
    return sorted(
        number
        for region in _extract_docstrings(source)
        for number in _find_lists_after_text_in_docstring(region)
    )


def find_long_lines(source: str) -> list[int]:
    """Return the lines that run past LINE_MAX_CHARS, though they could wrap.

    Args:
        source: The file's text.
    """
    # A line may run over only when the word that crosses the limit is the first
    # word of its text, as a long link on a line of its own is: moving it to the
    # next line wouldn't help.
    return [
        number
        for number, line in enumerate(_split_lines(source), start=1)
        if _could_wrap(line.rstrip())
    ]


################################################################################
# Checks of docstring sections
################################################################################

# The sections that say what a function returns, and code in backticks, which
# may hold a colon even there.
_RETURNS_SECTIONS = frozenset({"Returns", "Yields"})
_BACKTICKED_CODE = re.compile(r"`[^`]*`")

# The first words that let a docstring leave out its Returns or Yields section,
# as Google's style guide allows when its summary says enough.
_RETURNING_WORDS = frozenset({"Return", "Returns", "Yield", "Yields"})

# The decorators that make a method a property, or its setter or deleter, as in
# `@name.setter`. A property's docstring describes it as an attribute, so it
# needs no Returns section.
_PROPERTY_DECORATORS = frozenset(
    {"property", "cached_property", "setter", "deleter"},
)

# The return types that mean a function never returns a value, and those of a
# generator, whose first type argument is what it yields.
_NO_VALUE_TYPES = frozenset({"NoReturn", "Never"})
_GENERATOR_TYPES = frozenset(
    {
        "Iterator",
        "Iterable",
        "Generator",
        "AsyncIterator",
        "AsyncIterable",
        "AsyncGenerator",
    },
)

# The parameters an Args section needn't list, as ruff's D417 skips them too:
# the object a method is called on.
_UNLISTED_PARAMETERS = frozenset({"self", "cls"})


@dataclass(frozen=True)
class _Section:
    """One section of a docstring, such as its Args.

    Attributes:
        heading: Its heading, without the colon.
        index: Its heading's line in the docstring, from 0.
        lines: The lines indented under its heading, but blank ones.
    """

    heading: str
    index: int
    lines: tuple[str, ...]


def _parse_sections(docstring: str) -> list[_Section]:
    """Return a docstring's sections, in order.

    Args:
        docstring: The docstring, as `ast.get_docstring` cleans it.
    """
    found: list[tuple[str, int, list[str]]] = []
    inside = False
    for index, line in enumerate(_split_lines(docstring)):
        # A line with no indentation is a heading, or text outside every
        # section.
        if line and not line[0].isspace():
            heading = _SECTION_HEADING.fullmatch(line)
            inside = heading is not None
            if heading:
                found.append((heading.group(1), index, []))
            continue

        # Keep each line indented under a heading.
        if inside and line.strip():
            found[-1][2].append(line)
    return [
        _Section(heading=heading, index=index, lines=tuple(lines))
        for heading, index, lines in found
    ]


def _parse_section_names(
    docstring: str,
    heading: str,
) -> list[str] | None:
    """Return the names a section of a docstring lists.

    Args:
        docstring: The docstring, as `ast.get_docstring` cleans it.
        heading: The section's heading, such as "Args".

    Returns:
        The names its entries give, or None if it has no such section.
    """
    sections = [
        section
        for section in _parse_sections(docstring)
        if section.heading == heading
    ]
    if not sections:
        return None
    # An entry starts at the section's indentation; the lines continuing it are
    # indented further.
    return [
        entry.group(1)
        for section in sections
        for line in section.lines
        if len(line) - len(line.lstrip()) == _SECTION_INDENT_COLUMNS
        and (entry := _ENTRY_NAME.match(line.lstrip()))
    ]


def _list_parameters(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[str]:
    """Return a function's parameters, as an Args section names them.

    Args:
        function: The function's definition.
    """
    arguments = function.args
    names = [
        argument.arg
        for argument in (
            *arguments.posonlyargs,
            *arguments.args,
            *arguments.kwonlyargs,
        )
    ]
    if arguments.vararg:
        names.append(f"*{arguments.vararg.arg}")
    if arguments.kwarg:
        names.append(f"**{arguments.kwarg.arg}")
    return names


def _list_parameters_to_document(
    function: ast.FunctionDef | ast.AsyncFunctionDef,
) -> list[str]:
    """Return the parameters an Args section must list.

    These are its parameters, but those in `_UNLISTED_PARAMETERS` or starting
    with `_`.

    Args:
        function: The function's definition.
    """
    return [
        name
        for name in _list_parameters(function)
        if name not in _UNLISTED_PARAMETERS
        and not name.lstrip("*").startswith("_")
    ]


def _list_target_attributes(target: ast.expr) -> Iterator[str]:
    """Yield the attributes of `self` an assignment's target sets.

    Args:
        target: What the assignment assigns to, which may unpack into several.
    """
    if isinstance(target, ast.Tuple | ast.List):
        for element in target.elts:
            yield from _list_target_attributes(element)
        return
    if isinstance(target, ast.Starred):
        yield from _list_target_attributes(target.value)
        return
    if not (
        isinstance(target, ast.Attribute)
        and isinstance(target.value, ast.Name)
        and target.value.id == "self"
    ):
        return
    yield target.attr


def _list_assigned_attributes(node: ast.AST) -> list[str]:
    """Return the attributes of `self` a statement assigns.

    Args:
        node: The statement, or any other node, which assigns none.
    """
    targets: list[ast.expr] = []
    if isinstance(node, ast.Assign):
        targets = node.targets
    if isinstance(node, ast.AnnAssign | ast.AugAssign | ast.For | ast.AsyncFor):
        targets = [node.target]
    if isinstance(node, ast.With | ast.AsyncWith):
        targets = [
            item.optional_vars
            for item in node.items
            if item.optional_vars is not None
        ]
    return [
        name for target in targets for name in _list_target_attributes(target)
    ]


def _list_method_nodes(
    method: ast.FunctionDef | ast.AsyncFunctionDef,
) -> Iterator[ast.AST]:
    """Yield the nodes in a method's body, but those of classes defined in it.

    Args:
        method: The method's definition.
    """
    # A class defined in a method has a `self` of its own.
    pending: list[ast.AST] = list(method.body)
    while pending:
        node = pending.pop()
        yield node
        if not isinstance(node, ast.ClassDef):
            pending.extend(ast.iter_child_nodes(node))


def _list_public_attributes(class_node: ast.ClassDef) -> list[str]:
    """Return a class's public attributes, which its Attributes section lists.

    These are the names its body declares with a type, then those its methods
    assign to `self`, each once, but those starting with `_`.

    Args:
        class_node: The class's definition.
    """
    # A name the class body assigns without a type, such as an enum member, is a
    # constant, with a docstring of its own.
    declared = [
        statement.target.id
        for statement in class_node.body
        if isinstance(statement, ast.AnnAssign)
        and isinstance(statement.target, ast.Name)
    ]
    assigned = [
        name
        for statement in class_node.body
        if isinstance(statement, ast.FunctionDef | ast.AsyncFunctionDef)
        for node in _list_method_nodes(statement)
        for name in _list_assigned_attributes(node)
    ]
    return [
        name
        for name in dict.fromkeys([*declared, *assigned])
        if not name.startswith("_")
    ]


def _list_statement_lists(
    tree: ast.AST,
) -> Iterator[tuple[ast.AST, str, list[ast.stmt]]]:
    """Yield every list of statements in a tree, with what holds it.

    Args:
        tree: The tree, such as a parsed module.

    Yields:
        Each list's node, the node's field holding it, and the statements.
    """
    for node in ast.walk(tree):
        # Only these hold statements: in an expression, such as a lambda, a
        # field named `body` holds an expression.
        if not isinstance(
            node,
            ast.mod | ast.stmt | ast.excepthandler | ast.match_case,
        ):
            continue
        for field in ("body", "orelse", "finalbody"):
            statements = [
                statement
                for statement in getattr(node, field, ())
                if isinstance(statement, ast.stmt)
            ]
            if not statements:
                continue
            yield node, field, statements


def _extract_name(expression: ast.expr) -> str | None:
    """Return the name an expression ends in, as a decorator or type gives it.

    Args:
        expression: The expression, such as `property` or `typing.Never`.

    Returns:
        The last name in it, or None if it isn't a name or an attribute.
    """
    if isinstance(expression, ast.Name):
        return expression.id
    if isinstance(expression, ast.Attribute):
        return expression.attr
    return None


def _is_property(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return whether a method is a property, or its setter or deleter.

    Args:
        function: The method's definition.
    """
    return any(
        _extract_name(decorator) in _PROPERTY_DECORATORS
        for decorator in function.decorator_list
    )


def _returns_value(function: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    """Return whether a function's return type says it returns a value.

    A function without a return type is taken to return none, as it can't be
    told, and so is a generator that yields only None, as a pytest fixture may.

    Args:
        function: The function's definition.

    Raises:
        SyntaxError: If the return type is a string that isn't valid Python.
    """
    # A return type written as a string holds the type's code.
    returns = function.returns
    if isinstance(returns, ast.Constant) and isinstance(returns.value, str):
        returns = ast.parse(returns.value, mode="eval").body

    if returns is None:
        return False
    if isinstance(returns, ast.Constant) and returns.value is None:
        return False
    if (
        isinstance(returns, ast.Subscript)
        and _extract_name(returns.value) in _GENERATOR_TYPES
    ):
        yielded = returns.slice
        if isinstance(yielded, ast.Tuple) and yielded.elts:
            yielded = yielded.elts[0]
        return not (isinstance(yielded, ast.Constant) and yielded.value is None)
    return _extract_name(returns) not in _NO_VALUE_TYPES


def _list_documented_functions(
    source: str,
) -> Iterator[tuple[ast.FunctionDef | ast.AsyncFunctionDef, str]]:
    """Yield each function in a file that has a docstring.

    The docstring is cleaned, as `ast.get_docstring` cleans it.

    Args:
        source: A Python file's text.

    Yields:
        Each function's definition, and its docstring.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            continue
        docstring = ast.get_docstring(node)
        if docstring is None:
            continue
        yield node, docstring


def find_args_problems(source: str) -> list[tuple[int, str]]:
    """Return the arguments functions' Args sections get wrong.

    What's wrong is a documented function with arguments but no Args section, or
    a name its Args section lists that isn't an argument.

    Args:
        source: A Python file's text.

    Returns:
        The line each function's docstring starts on, with what's wrong.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    # Google's style guide lists every argument. ruff's D417 checks that an Args
    # section lists them all, but not that there is one, or that each name it
    # lists is an argument.
    found: list[tuple[int, str]] = []
    for node, docstring in _list_documented_functions(source):
        number = node.body[0].lineno
        listed = _parse_section_names(docstring=docstring, heading="Args")
        if listed is None and _list_parameters_to_document(node):
            found.append((number, _MESSAGE_NO_ARGS))
        parameters = _list_parameters(node)
        found += [
            (number, f"the Args section lists {name}, not an argument")
            for name in listed or []
            if name not in parameters
        ]
    return sorted(found)


def find_attribute_problems(source: str) -> list[tuple[int, str]]:
    """Return the public attributes classes' Attributes sections get wrong.

    What's wrong is an attribute the section doesn't list, or a name it lists
    that isn't an attribute.

    Args:
        source: A Python file's text.

    Returns:
        The line each class's docstring starts on, with what's wrong.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    found: list[tuple[int, str]] = []
    for node in ast.walk(ast.parse(source)):
        if not isinstance(node, ast.ClassDef):
            continue
        docstring = ast.get_docstring(node)
        if docstring is None:
            continue
        number = node.body[0].lineno
        attributes = _list_public_attributes(node)
        listed = (
            _parse_section_names(docstring=docstring, heading="Attributes")
            or []
        )
        found += [
            (number, f"list the attribute {name} in an Attributes section")
            for name in attributes
            if name not in listed
        ]
        found += [
            (number, f"the Attributes section lists {name}, not an attribute")
            for name in listed
            if name not in attributes
        ]
    return sorted(found)


def find_attribute_docstrings(source: str) -> list[int]:
    """Return the docstrings of a class's attributes.

    Such a docstring is a string after an attribute declared with a type in a
    class body, or after an assignment to an attribute of `self`.

    Args:
        source: A Python file's text.

    Returns:
        The line each such docstring starts on.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    # Google's style guide describes a class's attributes in its docstring. A
    # string after a constant, assigned without a type, is its docstring.
    found: list[int] = []
    for node, field, statements in _list_statement_lists(ast.parse(source)):
        for before, statement in itertools.pairwise(statements):
            if not _is_string(statement):
                continue
            declared = (
                isinstance(node, ast.ClassDef)
                and field == "body"
                and isinstance(before, ast.AnnAssign)
            )
            assigned = isinstance(
                before,
                ast.Assign | ast.AnnAssign | ast.AugAssign,
            ) and bool(_list_assigned_attributes(before))
            if not (declared or assigned):
                continue
            found.append(statement.lineno)
    return sorted(found)


def find_long_returns(source: str) -> list[int]:
    """Return the docstrings whose Returns or Yields runs long, or has a colon.

    Args:
        source: A Python file's text.

    Returns:
        The line each such docstring starts on.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    # Returns and Yields hold one line, without a colon: Sphinx's napoleon
    # extension takes the text before a colon as the value's type, and VS Code
    # shows each line as a value of its own.
    return sorted(
        node.body[0].lineno
        for node, docstring in _list_documented_functions(source)
        if any(
            section.heading in _RETURNS_SECTIONS
            and (
                len(section.lines) > 1
                or ":" in _BACKTICKED_CODE.sub("", "".join(section.lines))
            )
            for section in _parse_sections(docstring)
        )
    )


def find_missing_returns(source: str) -> list[int]:
    """Return the docstrings of functions that don't say what they return.

    Such a function returns a value, by its return type, and isn't a property;
    its docstring has no Returns or Yields section, and its summary doesn't
    start with "Return" or "Yield".

    Args:
        source: A Python file's text.

    Returns:
        The line each such docstring starts on.

    Raises:
        SyntaxError: If the file isn't valid Python.
    """
    # Google's style guide leaves out Returns only for a function that returns
    # None, or one whose summary starts with "Return" or "Yield" and says
    # enough. A property's docstring describes it as an attribute instead.
    found: list[int] = []
    for node, docstring in _list_documented_functions(source):
        if not _returns_value(node) or _is_property(node):
            continue
        words = docstring.split(maxsplit=1)
        if words and words[0] in _RETURNING_WORDS:
            continue
        if any(
            section.heading in _RETURNS_SECTIONS
            for section in _parse_sections(docstring)
        ):
            continue
        found.append(node.body[0].lineno)
    return sorted(found)


################################################################################
# Running the checks
################################################################################

CONFIG_SUFFIXES = (".yml", ".yaml", ".toml")
"""The settings files, by suffix, whose `#` comments are prose too."""

CONFIG_NAMES = (".gitattributes", ".gitignore")
"""The settings files, by name, whose `#` comments are prose too."""

MARKDOWN_SUFFIXES = (".md",)
"""The Markdown files, by suffix, every line of which must be ASCII."""

# Text is UTF-8 without a byte-order mark: invisible bytes some editors put
# first, which git shows as a change and some tools stumble on. UTF-16 text
# starts with a mark of its own.
_BYTE_ORDER_MARK = "\ufeff"
_UTF_16_MARKS = (codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)


def _list_files(paths: list[str]) -> Iterator[pathlib.Path]:
    """Yield the files at or under the given paths.

    Args:
        paths: The paths, of files or directories.
    """
    for path in map(pathlib.Path, paths):
        if path.is_dir():
            yield from sorted(
                found for found in path.rglob("*") if found.is_file()
            )
        else:
            yield path


def _read_text(path: pathlib.Path) -> str | None:
    """Return a file's text, each line ended by a newline, or None if binary.

    Args:
        path: The file's path.

    Raises:
        UnicodeDecodeError: If it's text, but not UTF-8, as UTF-16 text is.
        OSError: If it can't be read, as when it doesn't exist.
    """
    data = path.read_bytes()
    # UTF-16 text is full of null bytes, so look for its mark first, or it would
    # pass for a binary file.
    if data.startswith(_UTF_16_MARKS):
        raise UnicodeDecodeError("utf-16", data, 0, len(_UTF_16_MARKS[0]), "")
    if b"\0" in data:
        return None
    # End every line with a newline, as a lone carriage return ends one in
    # Python, Markdown, and YAML too.
    text = data.decode("utf-8")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _pair_with_message(
    numbers: list[int],
    message: str,
) -> list[tuple[int, str]]:
    """Return each line number, paired with the same message.

    Args:
        numbers: The line numbers.
        message: The message for every one of them.
    """
    return [(number, message) for number in numbers]


def _is_config(path: pathlib.Path) -> bool:
    """Return whether a file is a settings file with `#` comments.

    Args:
        path: The file's path.
    """
    return path.suffix in CONFIG_SUFFIXES or path.name in CONFIG_NAMES


def _is_ascii_throughout(path: pathlib.Path) -> bool:
    """Return whether every line of a file must be ASCII: Markdown, or settings.

    Args:
        path: The file's path.
    """
    return path.suffix in MARKDOWN_SUFFIXES or _is_config(path)


def _find_prose_problems(regions: list[list[Line]]) -> list[tuple[int, str]]:
    """Return the problems any file's prose can have.

    Args:
        regions: The file's prose, as regions of lines.

    Returns:
        Each problem's line number and message.
    """
    return [
        *_pair_with_message(
            numbers=find_early_breaks(regions),
            message=_MESSAGE_EARLY_BREAK,
        ),
        *_pair_with_message(
            numbers=find_other_bullets(regions),
            message=_MESSAGE_OTHER_BULLET,
        ),
        *_pair_with_message(
            numbers=find_double_backticks(regions),
            message=_MESSAGE_DOUBLE_BACKTICKS,
        ),
    ]


def _find_python_problems(source: str) -> list[tuple[int, str]]:
    """Return the problems a Python file's text can have.

    Code that isn't valid Python is one problem, where it goes wrong.

    Args:
        source: The file's text.

    Returns:
        Each problem's line number and message.
    """
    # Python's own tools read the file, so code they can't read is reported
    # where it goes wrong, and the other files are still checked. ruff and
    # pyright report it in more detail.
    try:
        regions = extract_python_regions(source)
        return [
            *_find_prose_problems(regions),
            *_pair_with_message(
                numbers=find_non_ascii_prose(regions),
                message=_MESSAGE_NOT_ASCII,
            ),
            *_pair_with_message(
                numbers=find_lists_after_text(source),
                message=_MESSAGE_LIST_AFTER_TEXT,
            ),
            *_pair_with_message(
                numbers=find_exception_comments(source),
                message=_MESSAGE_EXCEPTION_COMMENT,
            ),
            *find_args_problems(source),
            *_pair_with_message(
                numbers=find_missing_returns(source),
                message=_MESSAGE_NO_RETURNS,
            ),
            *find_attribute_problems(source),
            *_pair_with_message(
                numbers=find_long_returns(source),
                message=_MESSAGE_LONG_RETURNS,
            ),
            *_pair_with_message(
                numbers=find_attribute_docstrings(source),
                message=_MESSAGE_ATTRIBUTE_DOCSTRING,
            ),
        ]
    except SyntaxError as error:
        return [(error.lineno or 1, f"this isn't valid Python: {error.msg}")]
    except tokenize.TokenError as error:
        reason, (number, _) = error.args
        return [(number, f"this isn't valid Python: {reason}")]


def _find_problems(
    path: pathlib.Path,
    source: str,
) -> list[tuple[int, str]]:
    """Return each problem in a file's text: its line number and message.

    Args:
        path: The file's path, which says what kind of file it is.
        source: The file's text.
    """
    found: list[tuple[int, str]] = []
    if source.startswith(_BYTE_ORDER_MARK):
        found.append((1, _MESSAGE_BYTE_ORDER_MARK))
        source = source.removeprefix(_BYTE_ORDER_MARK)
    # Every file's lines are checked for control characters, Python's too.
    found += _pair_with_message(
        numbers=find_control_character_lines(source),
        message=_MESSAGE_CONTROL_CHARACTER,
    )
    # ruff checks the lines of Python files; every other file's are checked
    # here.
    if path.suffix == ".py":
        found += _find_python_problems(source)
    else:
        found += _pair_with_message(
            numbers=find_long_lines(source),
            message=_MESSAGE_LONG_LINE,
        )
        if _is_config(path):
            found += _find_prose_problems(extract_config_regions(source))
        if _is_ascii_throughout(path):
            found += _pair_with_message(
                numbers=find_non_ascii_lines(source),
                message=_MESSAGE_NOT_ASCII,
            )
    return sorted(found)


def main(argv: list[str]) -> ExitCode:
    """Check the files under the given paths.

    Args:
        argv: The paths to check, from the command line.

    Returns:
        The exit code.

    Raises:
        OSError: If a file can't be read, as when it doesn't exist.
    """
    if not argv:
        print("usage: python tools/check_text.py PATH ...")
        return ExitCode.USAGE
    failed = False
    for path in _list_files(argv):
        try:
            source = _read_text(path)
        except UnicodeDecodeError:
            failed = True
            print(f"{path}: this file isn't UTF-8 text; save it as UTF-8")
            continue
        if source is None:
            continue  # a binary file, such as an image, isn't text
        for number, problem in _find_problems(path=path, source=source):
            failed = True
            print(f"{path}:{number}: {problem}")
    return ExitCode.PROBLEMS if failed else ExitCode.OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
