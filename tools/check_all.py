# SPDX-License-Identifier: GPL-3.0-or-later
"""Run every check CI runs, so a pull request can pass the first time.

Run as `uv run python tools/check_all.py` before opening a pull request. It runs
each check even after one fails, then names the ones that failed, and exits with
1 if any did. It changes no files. The tests run once, on this system's Python;
CI also runs them on every supported system and Python.
"""

import argparse
import logging
import os
import pathlib
import shutil
import subprocess
import sys
import tomllib
from collections.abc import Callable

from exit_code import ExitCode

ROOT = pathlib.Path(__file__).resolve().parents[1]
"""The repository's top directory; every check runs from it."""

TESTS = "Tests"
"""The name of the check that runs the tests, which `--no-tests` skips."""

PYTHON_SUFFIX = ".py"
"""The suffix of the files that are Python code."""

PYRIGHT_PLATFORMS = {"Windows": "Windows", "Linux": "Linux", "macOS": "Darwin"}
"""Each system pyright checks the code for: its name, then pyright's."""

# Reports a check that can't run, with its traceback.
_logger = logging.getLogger(__name__)

# GitHub Actions folds the lines between ::group:: and ::endgroup:: under a
# heading.
_IN_GITHUB_ACTIONS = os.environ.get("GITHUB_ACTIONS") == "true"


def _run_check(run: Callable[[], bool]) -> bool:
    """Run a check, failing it if it can't run.

    Args:
        run: The check: it returns whether it passed.

    Returns:
        Whether it passed.
    """
    # Whatever goes wrong, such as git missing or a bug in a check, report it in
    # full and fail this check, so the others still run. The traceback shows a
    # bug as clearly as a crash would.
    try:
        return run()
    except Exception as error:
        if isinstance(error, subprocess.CalledProcessError) and error.stderr:
            print(error.stderr.rstrip())  # git's own reason
        _logger.exception("This check couldn't run")
        return False


def _run(*command: str) -> bool:
    """Run a program from ROOT.

    Args:
        *command: The program's full path, then its arguments.

    Returns:
        Whether it succeeded.
    """
    # Only Python itself, by full path, with fixed arguments and the names of
    # the repository's own files.
    return subprocess.run(command, cwd=ROOT, check=False).returncode == 0


def _make_python_check(*arguments: str) -> Callable[[], bool]:
    """Return a check that runs this Python with these arguments.

    Args:
        *arguments: The arguments to give Python.
    """
    return lambda: _run(sys.executable, *arguments)


def _make_python_files_check(
    list_files: Callable[[], list[str]],
    *arguments: str,
) -> Callable[[], bool]:
    """Return a check that runs this Python on some of the repository's files.

    Args:
        list_files: Lists the files. The check calls `list_files` each time it
            runs, and passes on whatever `list_files` raises.
        *arguments: The arguments to give Python, before the files.
    """
    return lambda: _run(sys.executable, *arguments, *list_files())


def _start_group(name: str) -> None:
    """Print a check's heading, as a folding group in GitHub Actions.

    Args:
        name: The check's name.
    """
    # Flush, so the heading comes before the output of the check's program.
    if _IN_GITHUB_ACTIONS:
        print(f"::group::{name}", flush=True)
    else:
        print(f"== {name}", flush=True)


def _end_group() -> None:
    """End a check's folding group in GitHub Actions."""
    if _IN_GITHUB_ACTIONS:
        print("::endgroup::", flush=True)


def list_repository_files() -> list[str]:
    """Return the files git tracks, or would track, relative to ROOT.

    Ignored files are left out, and so are tracked files deleted from the
    working tree.

    Raises:
        FileNotFoundError: If git isn't installed.
        subprocess.CalledProcessError: If git fails.
    """
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git isn't installed, or isn't on the PATH.")
    # Only git, by full path, with fixed arguments. With -z, names come
    # separated by null characters and exactly as they are, where git would
    # otherwise quote and escape unusual ones (`cafe.py` with an acute accent on
    # the e becomes "caf\303\251.py"), so they'd match no file and slip past
    # every check.
    listed = subprocess.run(
        [
            git,
            "ls-files",
            "-z",
            "--cached",
            "--others",
            "--exclude-standard",
        ],
        cwd=ROOT,
        capture_output=True,
        check=True,
        text=True,
        encoding="utf-8",
    ).stdout.split("\0")
    return sorted({name for name in listed if (ROOT / name).is_file()})


def list_python_files() -> list[str]:
    """Return the repository's Python files.

    Raises:
        FileNotFoundError: If git isn't installed.
        subprocess.CalledProcessError: If git fails.
    """
    return [
        name for name in list_repository_files() if name.endswith(PYTHON_SUFFIX)
    ]


def list_text_files() -> list[str]:
    """Return the files the text check reads: all but its exceptions.

    Raises:
        FileNotFoundError: If git isn't installed.
        subprocess.CalledProcessError: If git fails.
    """
    with (ROOT / "pyproject.toml").open("rb") as settings:
        excluded = set(tomllib.load(settings)["tool"]["check-text"]["exclude"])
    return [name for name in list_repository_files() if name not in excluded]


def list_checks() -> list[tuple[str, Callable[[], bool]]]:
    """Return each check's name and the function that runs it, in order."""
    # Every file is checked unless .gitignore, or an exception in
    # pyproject.toml, leaves it out, so the checks that take files get them from
    # git rather than from a list of directories.
    #
    # The lock file must match pyproject.toml, and name only PyPI. ruff doesn't
    # re-wrap comments and docstrings, or read files other than Python, so the
    # text check does. Neither ruff nor pyright knows Disc Badger's import
    # rules, so import-linter checks them. pyright only checks the code for the
    # system it's told it's on, so it checks each one.
    return [
        (
            "File names",
            # After --, a name starting with - is read as a name, not an option.
            _make_python_files_check(
                list_repository_files,
                "tools/check_file_names.py",
                "--",
            ),
        ),
        ("Lock file", _make_python_check("tools/check_lock.py")),
        ("Formatting", _make_python_check("-m", "ruff", "format", "--check")),
        ("Lint", _make_python_check("-m", "ruff", "check")),
        # import-linter can't be run with -m, so this calls its command.
        (
            "Imports",
            _make_python_check(
                "-c",
                "from importlinter.cli import lint_imports_command; "
                "lint_imports_command()",
            ),
        ),
        (
            "Text",
            _make_python_files_check(list_text_files, "tools/check_text.py"),
        ),
        *[
            (
                f"Types ({name})",
                _make_python_files_check(
                    list_python_files,
                    "-m",
                    "pyright",
                    "--pythonplatform",
                    platform,
                ),
            )
            for name, platform in PYRIGHT_PLATFORMS.items()
        ],
        (TESTS, _make_python_check("-m", "pytest")),
    ]


def main(argv: list[str]) -> ExitCode:
    """Run the checks.

    Args:
        argv: The command line's arguments, without the program's name.

    Returns:
        The exit code.

    Raises:
        SystemExit: For `--help` or a usage error, as argparse does.
    """
    # Read the options.
    parser = argparse.ArgumentParser(
        prog="python tools/check_all.py",
        description="Run every check CI runs.",
    )
    # add_argument returns the new argument, which isn't needed.
    _ = parser.add_argument(
        "--no-tests",
        action="store_true",
        help="skip the tests, which CI runs in a job of their own",
    )
    options = parser.parse_args(argv)

    # Run every check, even after one fails, so all the problems show at once.
    failed: list[str] = []
    for name, run in list_checks():
        if options.no_tests and name == TESTS:
            continue
        _start_group(name)
        if not _run_check(run):
            failed.append(name)
        _end_group()

    # If any checks failed, say which.
    if failed:
        print(f"Failed: {', '.join(failed)}.")
        return ExitCode.PROBLEMS
    print("Every check passed.")
    return ExitCode.OK


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
