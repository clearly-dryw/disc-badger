# SPDX-License-Identifier: GPL-3.0-or-later
"""The version line: the installed version, then the commit if not a release."""

from importlib import metadata

import pytest

from disc_badger.cli import version
from disc_badger.cli.version import build_details, version_text

VERSION_LINE_START = f"disc-badger {metadata.version('disc-badger')}"


def test_the_version_line_names_the_installed_version() -> None:
    assert version_text().startswith(VERSION_LINE_START)


def test_without_a_record_only_the_version_is_shown(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(version, "_BUILD_INFO_NAME", "missing.json")
    assert version_text() == VERSION_LINE_START


@pytest.mark.parametrize(
    ("build_info", "details"),
    [
        (
            {
                "commit": "1a2b3c4",
                "uncommitted_changes": False,
                "release": False,
            },
            "commit 1a2b3c4",
        ),
        (
            {
                "commit": "1a2b3c4",
                "uncommitted_changes": True,
                "release": False,
            },
            "commit 1a2b3c4, uncommitted changes",
        ),
        (
            {
                "commit": "1a2b3c4",
                "uncommitted_changes": False,
                "release": True,
            },
            "",
        ),
    ],
    ids=["commit", "uncommitted changes", "release"],
)
def test_build_details(
    build_info: dict[str, object],
    details: str,
) -> None:
    assert build_details(build_info) == details
