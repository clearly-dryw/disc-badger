# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from collections.abc import Mapping

import pytest

from disc_badger.disc import (
    DiscFormatError,
    DiscType,
    DiscUnsupportedError,
    UnreadError,
)
from disc_badger.disc.disc_type import read_disc_type
from tests.fakes import BLU_RAY_INDEX, UHD_INDEX, FileSourceFake

# The files that make a disc a DVD-Video, a Blu-ray, or a UHD.
DVD_VIDEO_FILES = {"VIDEO_TS/VIDEO_TS.IFO": b"DVDVIDEO-VMG"}
BLU_RAY_FILES = {"BDMV/index.bdmv": BLU_RAY_INDEX}
UHD_FILES = {"BDMV/index.bdmv": UHD_INDEX}

# Errors a file source may raise for a path it can't check.
UNREAD = UnreadError(lba=1)
UNREAD_LATER = UnreadError(lba=2)
NOT_VALID = DiscFormatError("not valid")


def read_type(
    files: dict[str, bytes],
    errors: Mapping[str, UnreadError | DiscFormatError] | None = None,
) -> DiscType:
    """Return the type of a disc holding `files`.

    Args:
        files: Each file's data, by its path.
        errors: The error each operation on a path raises, by the path, as
            `FileSourceFake` takes them.
    """
    return read_disc_type(FileSourceFake(files=files, errors=errors))


################################################################################
# DVD-Video
################################################################################


@pytest.mark.parametrize(
    "files",
    [
        DVD_VIDEO_FILES,
        {"VIDEO_TS/VIDEO_TS.BUP": b"DVDVIDEO-VMG"},
    ],
    ids=["IFO", "only its backup"],
)
def test_a_dvd_video_directory_makes_a_dvd(files: dict[str, bytes]) -> None:
    assert read_type(files) == DiscType.DVD_VIDEO


def test_a_dvd_is_found_by_its_backup_if_its_ifo_cant_be_checked(
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = {
        "VIDEO_TS/VIDEO_TS.IFO": b"DVDVIDEO-VMG",
        "VIDEO_TS/VIDEO_TS.BUP": b"DVDVIDEO-VMG",
    }
    with caplog.at_level(logging.WARNING):
        disc_type = read_type(
            files=files,
            errors={"VIDEO_TS/VIDEO_TS.IFO": UNREAD},
        )
    assert disc_type == DiscType.DVD_VIDEO
    assert caplog.messages == [
        "VIDEO_TS/VIDEO_TS.IFO can't be checked (sector 1 wasn't read)",
    ]


def test_a_dvd_whose_backup_alone_cant_be_checked_raises(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The backup may be there or not, so the type isn't known.
    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(DiscFormatError) as error_info,
    ):
        # It raises, so there is no result to use.
        _ = read_type(
            files={"VIDEO_TS/VIDEO_TS.BUP": b"DVDVIDEO-VMG"},
            errors={"VIDEO_TS/VIDEO_TS.BUP": NOT_VALID},
        )
    assert error_info.value is NOT_VALID
    assert caplog.messages == [
        "no file VIDEO_TS/VIDEO_TS.IFO",
        "VIDEO_TS/VIDEO_TS.BUP can't be checked (not valid)",
    ]


@pytest.mark.parametrize(
    "bup_error",
    [UNREAD_LATER, None],
    ids=["backup can't be checked", "no backup"],
)
def test_a_dvd_that_cant_be_checked_raises_the_first_error(
    bup_error: UnreadError | None,
) -> None:
    # The IFO may be there or not, so the type isn't known.
    files = {"VIDEO_TS/VIDEO_TS.IFO": b"DVDVIDEO-VMG"}
    errors: dict[str, UnreadError | DiscFormatError] = {
        "VIDEO_TS/VIDEO_TS.IFO": UNREAD,
    }
    if bup_error is not None:
        files["VIDEO_TS/VIDEO_TS.BUP"] = b"DVDVIDEO-VMG"
        errors["VIDEO_TS/VIDEO_TS.BUP"] = bup_error
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_type(files=files, errors=errors)
    assert error_info.value is UNREAD


################################################################################
# Blu-ray
################################################################################


@pytest.mark.parametrize(
    ("header", "disc_type"),
    [
        (b"INDX0100", DiscType.BLU_RAY),
        (b"INDX0200", DiscType.BLU_RAY),
        (b"INDX0240", DiscType.BLU_RAY),
        (b"INDX0300", DiscType.UHD),
    ],
)
def test_index_version_tells_a_uhd_apart(
    header: bytes,
    disc_type: DiscType,
) -> None:
    assert read_type({"BDMV/index.bdmv": header + bytes(32)}) == disc_type


def test_a_playlist_directory_makes_a_blu_ray_without_an_index(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Without either copy of index.bdmv, whether it's a UHD isn't known. The
    # missing copies are logged only for debugging.
    with caplog.at_level(logging.DEBUG):
        disc_type = read_type({"BDMV/PLAYLIST/00000.mpls": b"MPLS0200"})
    assert disc_type == DiscType.BLU_RAY_OR_UHD
    assert [record.levelno for record in caplog.records] == [
        logging.DEBUG,
        logging.DEBUG,
        logging.WARNING,
    ]
    assert caplog.messages == [
        "no file BDMV/index.bdmv",
        "no file BDMV/BACKUP/index.bdmv",
        (
            "whether the disc is a UHD isn't known "
            "(neither copy of index.bdmv could be used)"
        ),
    ]


def test_an_index_is_used_before_its_backup() -> None:
    # The backup would make the disc a UHD, so a Blu-ray shows it wasn't used.
    files = {
        "BDMV/index.bdmv": BLU_RAY_INDEX,
        "BDMV/BACKUP/index.bdmv": UHD_INDEX,
    }
    assert read_type(files) == DiscType.BLU_RAY


@pytest.mark.parametrize(
    ("index", "report"),
    [
        (
            b"MPLS0300" + bytes(32),
            "'BDMV/index.bdmv' starts with b'MPLS' (b'INDX' required)",
        ),
        (
            b"INDX03",
            "'BDMV/index.bdmv' is 6 bytes (at least 8 bytes required)",
        ),
    ],
    ids=["not an index", "too short"],
)
def test_an_index_that_cant_be_used_falls_back_to_its_backup(
    index: bytes,
    report: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = {
        "BDMV/index.bdmv": index,
        "BDMV/BACKUP/index.bdmv": UHD_INDEX,
    }
    with caplog.at_level(logging.WARNING):
        disc_type = read_type(files)
    assert disc_type == DiscType.UHD
    assert caplog.messages == [f"BDMV/index.bdmv can't be used ({report})"]


def test_an_index_that_cant_be_checked_falls_back_to_its_backup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = {
        "BDMV/index.bdmv": BLU_RAY_INDEX,
        "BDMV/BACKUP/index.bdmv": UHD_INDEX,
    }
    with caplog.at_level(logging.WARNING):
        disc_type = read_type(
            files=files,
            errors={"BDMV/index.bdmv": UNREAD},
        )
    assert disc_type == DiscType.UHD
    assert caplog.messages == [
        "BDMV/index.bdmv can't be checked (sector 1 wasn't read)",
    ]


def test_a_backup_index_alone_gives_the_type(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The missing first copy is logged only for debugging.
    with caplog.at_level(logging.WARNING):
        disc_type = read_type({"BDMV/BACKUP/index.bdmv": UHD_INDEX})
    assert disc_type == DiscType.UHD
    assert caplog.messages == []


def test_an_index_too_large_to_read_falls_back_to_its_backup(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Only the first copy is larger than the limit.
    files = {
        "BDMV/index.bdmv": BLU_RAY_INDEX + bytes(1),
        "BDMV/BACKUP/index.bdmv": UHD_INDEX,
    }
    limit = len(UHD_INDEX)
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        limit,
    )
    with caplog.at_level(logging.WARNING):
        disc_type = read_type(files)
    assert disc_type == DiscType.UHD
    assert caplog.messages == [
        (
            "BDMV/index.bdmv can't be used ('BDMV/index.bdmv' is "
            f"{limit + 1} bytes (at most {limit} bytes allowed))"
        ),
    ]


def test_an_index_too_large_to_read_still_makes_a_blu_ray(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The index can't be read, but it's there, so the disc holds a Blu-ray.
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(BLU_RAY_INDEX) - 1,
    )
    assert read_type(BLU_RAY_FILES) == DiscType.BLU_RAY_OR_UHD


@pytest.mark.parametrize(
    ("files", "errors", "messages"),
    [
        (
            {
                "BDMV/index.bdmv": b"MPLS0300",
                "BDMV/BACKUP/index.bdmv/FILE": b"",
            },
            {},
            [
                (
                    "BDMV/index.bdmv can't be used ('BDMV/index.bdmv' starts "
                    "with b'MPLS' (b'INDX' required))"
                ),
            ],
        ),
        (
            {
                "BDMV/index.bdmv": b"MPLS0300",
                "BDMV/BACKUP/index.bdmv": UHD_INDEX,
            },
            {"BDMV/BACKUP/index.bdmv": UNREAD},
            [
                (
                    "BDMV/index.bdmv can't be used ('BDMV/index.bdmv' starts "
                    "with b'MPLS' (b'INDX' required))"
                ),
                (
                    "BDMV/BACKUP/index.bdmv can't be checked "
                    "(sector 1 wasn't read)"
                ),
            ],
        ),
        (
            {
                "BDMV/index.bdmv": BLU_RAY_INDEX,
                "BDMV/BACKUP/index.bdmv": UHD_INDEX,
                "BDMV/PLAYLIST/00000.mpls": b"MPLS0200",
            },
            {"BDMV/index.bdmv": UNREAD, "BDMV/BACKUP/index.bdmv": NOT_VALID},
            [
                "BDMV/index.bdmv can't be checked (sector 1 wasn't read)",
                "BDMV/BACKUP/index.bdmv can't be checked (not valid)",
            ],
        ),
        (
            {
                "BDMV/index.bdmv": b"MPLS0300",
                "BDMV/PLAYLIST/00000.mpls": b"MPLS0200",
            },
            {"BDMV/PLAYLIST": UNREAD},
            [
                (
                    "BDMV/index.bdmv can't be used ('BDMV/index.bdmv' starts "
                    "with b'MPLS' (b'INDX' required))"
                ),
            ],
        ),
    ],
    ids=[
        "backup a directory",
        "backup can't be checked",
        "neither can be checked, playlists",
        "playlists not looked at",
    ],
)
def test_a_blu_ray_with_no_index_that_can_be_used_may_be_a_uhd(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
    messages: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        disc_type = read_type(files=files, errors=errors)
    assert disc_type == DiscType.BLU_RAY_OR_UHD
    assert caplog.messages == [
        *messages,
        (
            "whether the disc is a UHD isn't known "
            "(neither copy of index.bdmv could be used)"
        ),
    ]


@pytest.mark.parametrize(
    ("files", "errors"),
    [
        (
            {
                "BDMV/index.bdmv": BLU_RAY_INDEX,
                "BDMV/BACKUP/index.bdmv": UHD_INDEX,
            },
            {"BDMV/index.bdmv": UNREAD, "BDMV/BACKUP/index.bdmv": NOT_VALID},
        ),
        (
            {"BDMV/index.bdmv": BLU_RAY_INDEX},
            {"BDMV/index.bdmv": UNREAD},
        ),
        (
            {"BDMV/BACKUP/index.bdmv": UHD_INDEX},
            {"BDMV/BACKUP/index.bdmv": UNREAD},
        ),
        (
            {"BDMV/PLAYLIST/00000.mpls": b"MPLS0200"},
            {"BDMV/PLAYLIST": UNREAD},
        ),
        (
            {
                "BDMV/index.bdmv": BLU_RAY_INDEX,
                "BDMV/PLAYLIST/00000.mpls": b"MPLS0200",
            },
            {"BDMV/index.bdmv": UNREAD, "BDMV/PLAYLIST": UNREAD_LATER},
        ),
        (
            {"BDMV/index.bdmv": BLU_RAY_INDEX},
            {"BDMV": UNREAD},
        ),
    ],
    ids=[
        "neither copy",
        "index, no backup",
        "backup, no index",
        "playlist directory",
        "index, then playlist directory",
        "Blu-ray directory",
    ],
)
def test_a_blu_ray_that_cant_be_checked_raises_the_first_error(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
) -> None:
    # The disc may hold a Blu-ray directory or not, so the type isn't known.
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_type(files=files, errors=errors)
    assert error_info.value is UNREAD


# An index with a version Disc Badger doesn't know.
UNKNOWN_VERSION_INDEX = b"INDX0400" + bytes(32)


@pytest.mark.parametrize(
    ("files", "errors", "path"),
    [
        (
            {
                "BDMV/index.bdmv": UNKNOWN_VERSION_INDEX,
                "BDMV/BACKUP/index.bdmv": BLU_RAY_INDEX,
            },
            {},
            "BDMV/index.bdmv",
        ),
        (
            {
                "BDMV/index.bdmv": BLU_RAY_INDEX,
                "BDMV/BACKUP/index.bdmv": UNKNOWN_VERSION_INDEX,
            },
            {"BDMV/index.bdmv": UNREAD},
            "BDMV/BACKUP/index.bdmv",
        ),
    ],
    ids=["first copy", "backup, the first unread"],
)
def test_an_index_with_an_unknown_version_is_refused(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
    path: str,
) -> None:
    # In the first case, the backup would make the disc a Blu-ray, so refusing
    # shows it wasn't tried.
    with pytest.raises(DiscUnsupportedError) as error_info:
        # It raises, so there is no result to use.
        _ = read_type(files=files, errors=errors)
    assert str(error_info.value) == (
        f"{path!a} has version b'0400' "
        "(known versions: b'0100', b'0200', b'0240', b'0300')"
    )


@pytest.mark.parametrize(
    ("files", "errors", "disc_type"),
    [
        (
            {
                "VIDEO_TS/VIDEO_TS.IFO": b"DVDVIDEO-VMG",
                "VIDEO_TS/VIDEO_TS.BUP": b"DVDVIDEO-VMG",
            },
            {"VIDEO_TS/VIDEO_TS.BUP": UNREAD},
            DiscType.DVD_VIDEO,
        ),
        (
            {
                "BDMV/index.bdmv": BLU_RAY_INDEX,
                "BDMV/BACKUP/index.bdmv": UHD_INDEX,
            },
            {"BDMV/BACKUP/index.bdmv": UNREAD},
            DiscType.BLU_RAY,
        ),
    ],
    ids=["DVD-Video", "Blu-ray"],
)
def test_a_backup_isnt_looked_at_if_the_first_is_used(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
    disc_type: DiscType,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Looking at the backup would log that it can't be checked.
    with caplog.at_level(logging.WARNING):
        found = read_type(files=files, errors=errors)
    assert found == disc_type
    assert caplog.messages == []


################################################################################
# Neither directory
################################################################################


@pytest.mark.parametrize(
    "files",
    [
        {},
        {"README.TXT": b""},
        {"VIDEO_TS/VTS_01_1.VOB": b""},
        {"VIDEO_TS/VIDEO_TS.IFO/FILE": b""},
        {"VIDEO_TS": b""},
        {"BDMV/STREAM/00000.m2ts": b""},
        {"BDMV/index.bdmv/FILE": b""},
        {"BDMV/PLAYLIST": b""},
        {"BDMV": b""},
    ],
    ids=[
        "empty",
        "data",
        "DVD directory without an IFO",
        "IFO a directory",
        "DVD directory a file",
        "Blu-ray directory without an index or playlists",
        "index a directory",
        "playlist directory a file",
        "Blu-ray directory a file",
    ],
)
def test_a_disc_without_video_directories_isnt_a_video_disc(
    files: dict[str, bytes],
) -> None:
    assert read_type(files) == DiscType.NOT_VIDEO


################################################################################
# Both directories
################################################################################


@pytest.mark.parametrize(
    "files",
    [
        DVD_VIDEO_FILES | UHD_FILES,
        {"VIDEO_TS/VIDEO_TS.BUP": b"DVDVIDEO-VMG"} | UHD_FILES,
        DVD_VIDEO_FILES | {"BDMV/PLAYLIST/00000.mpls": b"MPLS0200"},
        DVD_VIDEO_FILES | {"BDMV/index.bdmv": b"MPLS0300"},
    ],
    ids=["IFO and index", "only a BUP", "only playlists", "index not valid"],
)
def test_a_disc_holding_both_is_refused(files: dict[str, bytes]) -> None:
    # The disc holds both directories, however each shows it, even if whether
    # the disc is a UHD isn't known.
    with pytest.raises(DiscUnsupportedError) as error_info:
        # It raises, so there is no result to use.
        _ = read_type(files)
    assert str(error_info.value) == (
        "the disc holds both a VIDEO_TS and a BDMV directory"
    )


@pytest.mark.parametrize(
    ("errors", "disc_type", "message"),
    [
        (
            {"BDMV": UNREAD},
            DiscType.DVD_VIDEO,
            (
                "whether the disc holds a Blu-ray directory isn't known "
                "(sector 1 wasn't read)"
            ),
        ),
        (
            {"VIDEO_TS": UNREAD},
            DiscType.UHD,
            (
                "whether the disc holds a DVD-Video directory isn't known "
                "(sector 1 wasn't read)"
            ),
        ),
    ],
    ids=["Blu-ray unread", "DVD-Video unread"],
)
def test_a_directory_that_cant_be_checked_doesnt_stop_the_other(
    errors: dict[str, UnreadError | DiscFormatError],
    disc_type: DiscType,
    message: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The disc may hold both, but that's too rare to refuse it over.
    with caplog.at_level(logging.WARNING):
        found = read_type(files=DVD_VIDEO_FILES | UHD_FILES, errors=errors)
    assert found == disc_type
    assert caplog.messages == [message]


@pytest.mark.parametrize(
    ("files", "errors"),
    [
        (
            DVD_VIDEO_FILES | UHD_FILES,
            {"VIDEO_TS": UNREAD, "BDMV": UNREAD_LATER},
        ),
        (DVD_VIDEO_FILES, {"VIDEO_TS": UNREAD}),
    ],
    ids=["both can't be checked", "no Blu-ray directory"],
)
def test_a_disc_whose_directories_cant_be_checked_raises_the_first_error(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Neither directory was found, so the type isn't known. The error is raised,
    # not also logged.
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(UnreadError) as error_info,
    ):
        # It raises, so there is no result to use.
        _ = read_type(files=files, errors=errors)
    assert error_info.value is UNREAD
    assert caplog.messages == []
