# SPDX-License-Identifier: GPL-3.0-or-later
"""What `disc-badger --version` prints."""

# The version is the one in `pyproject.toml`, from the installed package. The
# commit comes from the file `tools/hatch_build.py` writes when Disc Badger is
# built; it's missing when Disc Badger was built without git.

import json
from importlib import metadata, resources
from typing import Any

_BUILD_INFO_NAME = "_build_info.json"


def build_details(build_info: dict[str, Any]) -> str:
    """Return the commit, and whether it had uncommitted changes.

    Empty for a release, which its version alone identifies.

    Args:
        build_info: The build's details, as `tools/hatch_build.py` writes them.
    """
    if build_info["release"]:
        return ""
    if build_info["uncommitted_changes"]:
        return f"commit {build_info['commit']}, uncommitted changes"
    return f"commit {build_info['commit']}"


def version_text() -> str:
    """Return the version line.

    It takes one of these forms:

    - `disc-badger 1.2.3`
    - `disc-badger 1.2.3 (commit 1a2b3c4)`
    - `disc-badger 1.2.3 (commit 1a2b3c4, uncommitted changes)`
    """
    text = f"disc-badger {metadata.version('disc-badger')}"
    build_info_file = resources.files("disc_badger").joinpath(_BUILD_INFO_NAME)
    if not build_info_file.is_file():
        return text
    details = build_details(json.loads(build_info_file.read_text("utf-8")))
    return f"{text} ({details})" if details else text
