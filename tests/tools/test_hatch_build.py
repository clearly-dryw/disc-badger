# SPDX-License-Identifier: GPL-3.0-or-later
import json
import pathlib
import subprocess
from collections.abc import Callable
from dataclasses import asdict

import pytest

from disc_badger.cli.version import build_details
from tools import hatch_build

COMMIT = "1a2b3c4"
CHANGED_FILE = " M src/disc_badger/cli/version.py\n"


def _make_fake_git(
    status: str = "",
    tags: str = "",
) -> Callable[[list[str]], str]:
    """Return a stand-in for git, printing what a checkout of COMMIT would.

    Args:
        status: What `git status --porcelain` prints.
        tags: What `git tag --points-at HEAD` prints.
    """
    outputs = {
        "rev-parse": f"{COMMIT}\n",
        "status": status,
        "tag": tags,
    }

    def run_git(args: list[str]) -> str:
        return outputs[args[0]]

    return run_git


def _make_checkout(root: pathlib.Path) -> pathlib.Path:
    """Make `root` look like a checkout of version 0.1.0.

    Args:
        root: The directory to set up.

    Returns:
        The path of its build info record, which doesn't exist yet.
    """
    (root / ".git").mkdir()
    # write_text returns how many characters it wrote, which isn't needed.
    _ = (root / "pyproject.toml").write_text(
        '[project]\nversion = "0.1.0"\n',
        encoding="utf-8",
    )
    record = root / hatch_build.BUILD_INFO_PATH
    record.parent.mkdir(parents=True)
    return record


@pytest.mark.parametrize(
    ("status", "tags", "expected"),
    [
        (
            "",
            "",
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=False,
                release=False,
            ),
        ),
        (
            CHANGED_FILE,
            "",
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=True,
                release=False,
            ),
        ),
        (
            "?? src/disc_badger/new.py\n",  # a new file counts too
            "",
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=True,
                release=False,
            ),
        ),
        (
            "",
            "v0.1.0\n",
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=False,
                release=True,
            ),
        ),
        (  # the release's commit, but changed
            CHANGED_FILE,
            "v0.1.0\n",
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=True,
                release=False,
            ),
        ),
        (  # another version's tag
            "",
            "v0.0.9\n",
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=False,
                release=False,
            ),
        ),
    ],
    ids=[
        "clean",
        "changed",
        "new file",
        "release",
        "changed release",
        "other tag",
    ],
)
def test_read_build_info(
    status: str,
    tags: str,
    expected: hatch_build.BuildInfo,
) -> None:
    run_git = _make_fake_git(status=status, tags=tags)
    assert (
        hatch_build.read_build_info(version="0.1.0", run_git=run_git)
        == expected
    )


def test_a_checkout_gets_a_record(tmp_path: pathlib.Path) -> None:
    record = _make_checkout(tmp_path)
    hatch_build.record_build_info(root=tmp_path, run_git=_make_fake_git())
    assert json.loads(record.read_text(encoding="utf-8")) == {
        "commit": COMMIT,
        "uncommitted_changes": False,
        "release": False,
    }


def test_without_a_checkout_the_record_is_left_alone(
    tmp_path: pathlib.Path,
) -> None:
    # As in a source archive, which holds the record made with it.
    record = _make_checkout(tmp_path)
    (tmp_path / ".git").rmdir()
    _ = record.write_text("from the archive\n", encoding="utf-8")
    hatch_build.record_build_info(root=tmp_path, run_git=_make_fake_git())
    assert record.read_text(encoding="utf-8") == "from the archive\n"


def test_a_git_error_in_a_checkout_fails_the_build(
    tmp_path: pathlib.Path,
) -> None:
    _ = _make_checkout(tmp_path)

    def failing_git(args: list[str]) -> str:
        raise subprocess.CalledProcessError(returncode=128, cmd=["git", *args])

    with pytest.raises(subprocess.CalledProcessError):
        hatch_build.record_build_info(root=tmp_path, run_git=failing_git)
    assert not (tmp_path / hatch_build.BUILD_INFO_PATH).exists()


@pytest.mark.parametrize(
    ("info", "details"),
    [
        (
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=False,
                release=False,
            ),
            "commit 1a2b3c4",
        ),
        (
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=True,
                release=False,
            ),
            "commit 1a2b3c4, uncommitted changes",
        ),
        (
            hatch_build.BuildInfo(
                commit=COMMIT,
                uncommitted_changes=False,
                release=True,
            ),
            "",
        ),
    ],
    ids=["commit", "uncommitted changes", "release"],
)
def test_what_is_recorded_is_what_version_reads(
    info: hatch_build.BuildInfo,
    details: str,
) -> None:
    # The hook writes the record and the CLI reads it, so the two must agree on
    # its fields.
    recorded = json.loads(json.dumps(asdict(info)))
    assert build_details(recorded) == details
