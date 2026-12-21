# SPDX-License-Identifier: GPL-3.0-or-later
"""Paths to a disc's files: the names in them."""

import pytest

from disc_badger.disc.paths import split_path


@pytest.mark.parametrize(
    ("path", "names"),
    [
        ("VIDEO_TS/VIDEO_TS.IFO", ("VIDEO_TS", "VIDEO_TS.IFO")),
        ("\\BDMV\\PLAYLIST\\", ("BDMV", "PLAYLIST")),
        ("//BDMV//STREAM/00000.m2ts", ("BDMV", "STREAM", "00000.m2ts")),
        ("/", ()),
        ("", ()),
    ],
)
def test_split_path_gives_the_names_in_a_path(
    path: str,
    names: tuple[str, ...],
) -> None:
    assert split_path(path) == names


@pytest.mark.parametrize("path", ["BDMV/../VIDEO_TS", "./BDMV", "BDMV\\.."])
def test_split_path_refuses_dot_names(path: str) -> None:
    with pytest.raises(ValueError, match=r"^the path .* holds '\.\.?'$"):
        # It raises, so there is no result to use.
        _ = split_path(path)
