# SPDX-License-Identifier: GPL-3.0-or-later
"""Paths to a disc's files: the names in them."""

# A path names a file from the root directory, its names separated by `/` or
# `\`, such as `VIDEO_TS/VIDEO_TS.IFO`.

# Names that mean this directory and its parent in a path, so can't name a file:
# code joining names into paths would go somewhere else.
NAMES_RESERVED = (".", "..")


def split_path(path: str) -> tuple[str, ...]:
    """Return the names in `path`, from the root directory's down.

    Empty names are left out, so `/` and an empty path name the root directory.

    Args:
        path: A path from the root directory, its names separated by `/` or a
            backslash.

    Raises:
        ValueError: If a name is `.` or `..`.
    """
    names = tuple(name for name in path.replace("\\", "/").split("/") if name)
    for name in names:
        if name in NAMES_RESERVED:
            message = f"the path {path!a} holds {name!a}"
            raise ValueError(message)
    return names
