# SPDX-License-Identifier: GPL-3.0-or-later
"""Check that file and directory names keep to the rule in STYLE.md.

Run as `python tools/check_file_names.py PATH ...`, with paths written as git
writes them, directories separated by `/`. It prints each name that breaks the
rule, and exits with 1 if any do.
"""

import argparse
import re
import sys

from exit_code import ExitCode

# A file or directory name: ASCII letters, digits, ".", "_", and "-", not
# starting with "-". Other names cause trouble across systems and tools: macOS
# and Windows store accented letters differently, some tools mangle them,
# scripts trip over spaces, and a leading "-" makes a name look like an option.
_NAME_PART = re.compile(r"[A-Za-z0-9._][A-Za-z0-9._-]*")


def find_bad_file_names(names: list[str]) -> list[str]:
    """Return the names that break the rule.

    Args:
        names: The paths to check, as git writes them, directories separated by
            `/`.
    """
    return [
        name
        for name in names
        if not all(_NAME_PART.fullmatch(part) for part in name.split("/"))
    ]


def main(argv: list[str]) -> ExitCode:
    """Check the given names.

    Args:
        argv: The command line's arguments, without the program's name.

    Returns:
        The exit code.

    Raises:
        SystemExit: For `--help` or a usage error, as argparse does.
    """
    # Read the options.
    parser = argparse.ArgumentParser(
        prog="python tools/check_file_names.py",
        description="Check file and directory names.",
    )
    # add_argument returns the new argument, which isn't needed.
    _ = parser.add_argument("paths", nargs="*", metavar="PATH")
    options = parser.parse_args(argv)

    # Check the names, and say which to rename.
    bad = find_bad_file_names(options.paths)
    for name in bad:
        print(
            f"{name}: rename this file; names use only ASCII letters, digits, "
            "`.`, `_`, and `-`, and don't start with `-`",
        )
    return ExitCode.PROBLEMS if bad else ExitCode.OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
