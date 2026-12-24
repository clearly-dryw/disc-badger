# SPDX-License-Identifier: GPL-3.0-or-later
"""Record which commit Disc Badger is built from, for `disc-badger --version`.

hatchling runs this hook each time it builds or installs Disc Badger, as
`pyproject.toml` sets. It asks git which commit is checked out, whether there
are uncommitted changes, and whether the commit is the release of the version in
`pyproject.toml`, and writes this build info to BUILD_INFO_PATH, which the
package includes.
"""

# Disc Badger itself never runs git, so its build info is recorded when it's
# built. A development install is rebuilt when the commit or a source file
# changes (`cache-keys` in `pyproject.toml`), which keeps the build info
# current.

import json
import shutil
import subprocess
import tomllib
from collections.abc import Callable
from dataclasses import asdict, dataclass
from functools import partial
from pathlib import Path
from typing import Any, override

from hatchling.builders.config import BuilderConfig
from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUILD_INFO_PATH = Path("src/disc_badger/_build_info.json")
"""Where the build info goes, from the repository's root; git ignores it."""


@dataclass(frozen=True)
class BuildInfo:
    """What git says about the checkout being built.

    Attributes:
        commit: The commit's short hash.
        uncommitted_changes: Whether any file differs from the commit, new files
            included.
        release: Whether this is the release: the commit tagged with the
            version.
    """

    commit: str
    uncommitted_changes: bool
    release: bool


def _run_git(
    root: Path,
    args: list[str],
) -> str:
    """Return what git prints for `args`.

    Args:
        root: The directory to run git in.
        args: The arguments to give git.

    Raises:
        FileNotFoundError: If git isn't installed.
        subprocess.CalledProcessError: If git fails.
    """
    git = shutil.which("git")
    if git is None:
        raise FileNotFoundError("git isn't installed, or isn't on the PATH.")
    # Only git, by full path, with fixed arguments.
    return subprocess.run(
        [git, *args],
        cwd=root,
        capture_output=True,
        check=True,
        text=True,
    ).stdout


def read_build_info(
    version: str,
    run_git: Callable[[list[str]], str],
) -> BuildInfo:
    """Return what git says about the checkout.

    Args:
        version: The version in `pyproject.toml`, which a release's tag names.
        run_git: Runs git with the given arguments and returns what it prints.
            What it raises if git fails passes on to the caller.
    """
    # Ask for the commit, the changes, and the commit's tags.
    commit = run_git(["rev-parse", "--short", "HEAD"])
    status = run_git(["status", "--porcelain"])
    tags = run_git(["tag", "--points-at", "HEAD"])

    # A release is the commit tagged with the version, with nothing changed.
    uncommitted_changes = status.strip() != ""
    return BuildInfo(
        commit=commit.strip(),
        uncommitted_changes=uncommitted_changes,
        release=f"v{version}" in tags.split() and not uncommitted_changes,
    )


def record_build_info(
    root: Path,
    run_git: Callable[[list[str]], str],
) -> None:
    """Write BUILD_INFO_PATH for the checkout at `root`.

    Outside a git checkout, as when built from a source archive, leave the
    record alone: the archive holds the one made with it.

    Args:
        root: The repository's top directory.
        run_git: Runs git with the given arguments and returns what it prints.
            What it raises if git fails passes on to the caller.

    Raises:
        OSError: If the record can't be written.
    """
    # A checkout has `.git`, a directory, or a file in a linked worktree.
    if not (root / ".git").exists():
        return

    # Ask git about the version in pyproject.toml.
    pyproject = tomllib.loads(
        (root / "pyproject.toml").read_text(encoding="utf-8"),
    )
    info = read_build_info(
        version=pyproject["project"]["version"],
        run_git=run_git,
    )

    # Write the record. write_text returns how many characters it wrote, which
    # isn't needed.
    _ = (root / BUILD_INFO_PATH).write_text(
        json.dumps(asdict(info)) + "\n",
        encoding="utf-8",
        newline="\n",
    )


class BuildInfoHook(BuildHookInterface[BuilderConfig]):
    """The build hook that writes BUILD_INFO_PATH before each build."""

    @override
    def initialize(
        self,
        version: str,
        build_data: dict[str, Any],
    ) -> None:
        root = Path(self.root)
        record_build_info(root=root, run_git=partial(_run_git, root))
