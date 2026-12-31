# SPDX-License-Identifier: GPL-3.0-or-later

import logging
from collections.abc import Mapping

import pytest

from disc_badger.disc import SECTOR_SIZE_BYTES, DiscFormatError, UnreadError
from disc_badger.disc.dvd_video.ifo import IfoFile
from disc_badger.disc.file_source.file_source_udf import FileSourceUdf
from disc_badger.disc.udf import UdfFileSystem
from tests.fakes import (
    FileSourceFake,
    SectorSourceFake,
    make_sector_source,
    make_udf_sectors_with_files,
)

# The signatures restate the module's on purpose, to catch a wrong one.
SIGNATURE = b"DVDVIDEO-VMG"
OTHER_SIGNATURE = b"DVDVIDEO-VTS"
PRIMARY_PATH = "VIDEO_TS/VIDEO_TS.IFO"
BACKUP_PATH = "VIDEO_TS/VIDEO_TS.BUP"

# The last sector of a test IFO holds only this many bytes, so a read of it
# reads less than a whole sector.
LAST_SECTOR_SIZE_BYTES = 100

# Errors a file source may raise for a sector it can't give.
UNREAD = UnreadError(lba=1)
UNREAD_LATER = UnreadError(lba=2)
NOT_VALID = DiscFormatError("not valid")
ALSO_NOT_VALID = DiscFormatError("also not valid")


def make_ifo(
    marker: bytes,
    sector_count: int = 3,
    signature: bytes = SIGNATURE,
) -> bytes:
    """Return an IFO whose sectors each start with `marker` and their index.

    The first starts with `signature` before them. An IFO file's two copies hold
    the same bytes on a real disc; a test gives each its own marker, to tell
    which copy a sector came from.

    Args:
        marker: The bytes each sector starts with, after the signature.
        sector_count: How many sectors it takes; the last is partly full.
        signature: The bytes the IFO starts with.
    """
    sectors = [
        ((signature if index == 0 else b"") + marker + bytes([index])).ljust(
            SECTOR_SIZE_BYTES,
            b"-",
        )
        for index in range(sector_count)
    ]
    sectors[-1] = sectors[-1][:LAST_SECTOR_SIZE_BYTES]
    return b"".join(sectors)


PRIMARY = make_ifo(marker=b"PRIMARY")
BACKUP = make_ifo(marker=b"BACKUP")
FILES = {PRIMARY_PATH: PRIMARY, BACKUP_PATH: BACKUP}

# Copies with another kind of IFO's signature.
PRIMARY_OF_ANOTHER_KIND = make_ifo(marker=b"PRIMARY", signature=OTHER_SIGNATURE)
BACKUP_OF_ANOTHER_KIND = make_ifo(marker=b"BACKUP", signature=OTHER_SIGNATURE)


def take_sectors(
    data: bytes,
    first_index: int,
    last_index: int,
) -> bytes:
    """Return sectors `first_index` to `last_index` of `data`, the last too.

    Args:
        data: An IFO's data.
        first_index: The first sector's index, from 0.
        last_index: The last sector's index.
    """
    return data[
        first_index * SECTOR_SIZE_BYTES : (last_index + 1) * SECTOR_SIZE_BYTES
    ]


# The IFO's data, with the backup copy's second sector where the primary copy's
# couldn't be read.
PRIMARY_WITH_BACKUPS_SECOND = (
    take_sectors(data=PRIMARY, first_index=0, last_index=0)
    + take_sectors(data=BACKUP, first_index=1, last_index=1)
    + take_sectors(data=PRIMARY, first_index=2, last_index=2)
)


def read_ifo(
    files: Mapping[str, bytes] = FILES,
    errors: Mapping[str, UnreadError | DiscFormatError] | None = None,
    sector_errors: (
        Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
    ) = None,
) -> IfoFile:
    """Return `VIDEO_TS`'s IFO file, from a file source holding `files`.

    Args:
        files: Each file's data, by its path.
        errors: The error each operation on a path raises, as `FileSourceFake`
            takes them.
        sector_errors: The error a read of a sector of a file raises, as
            `FileSourceFake` takes them.
    """
    return IfoFile(
        file_source=FileSourceFake(
            files=files,
            errors=errors,
            sector_errors=sector_errors,
        ),
        name="VIDEO_TS",
    )


def read_whole(ifo: IfoFile) -> bytes:
    """Return the whole of an IFO file, as long as it says it is.

    Args:
        ifo: The IFO file.
    """
    return ifo.read_range(
        offset=0,
        size_bytes=ifo.size_bytes,
    )


################################################################################
# Finding a copy
################################################################################


# A backup copy with fewer sectors than the primary copy.
SHORTER_BACKUP = make_ifo(marker=b"BACKUP", sector_count=2)


def test_ifo_reads_from_the_primary_copy_without_the_backups_other_sectors(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The backup copy's first sector is read and checked when the IFO is opened,
    # without a warning. Every read of its other sectors would raise.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            sector_errors={(BACKUP_PATH, index): UNREAD for index in (1, 2)},
        )
        whole = read_whole(ifo)
    assert ifo.name == "VIDEO_TS"
    assert whole == PRIMARY
    assert not ifo.used_backup
    assert caplog.messages == []


@pytest.mark.parametrize("name", ["VTS_01_0", "VTS_10_0", "VTS_99_0"])
def test_ifo_checks_a_title_sets_ifo_for_its_signature(name: str) -> None:
    primary_path = f"VIDEO_TS/{name}.IFO"
    files = {
        primary_path: make_ifo(marker=b"PRIMARY", signature=OTHER_SIGNATURE)
    }
    ifo = IfoFile(file_source=FileSourceFake(files=files), name=name)
    assert not ifo.used_backup
    assert read_whole(ifo) == files[primary_path]


@pytest.mark.parametrize("name", ["VTS_00_0", "VTS_1_0", "VTS_01_1", "VIDEO"])
def test_ifo_raises_for_a_name_no_ifo_has(name: str) -> None:
    with pytest.raises(ValueError, match=rf"^no IFO is named '{name}' \("):
        # It raises, so there is no result to use.
        _ = IfoFile(file_source=FileSourceFake(files=FILES), name=name)


@pytest.mark.parametrize(
    ("files", "errors", "sector_errors"),
    [
        (FILES, {}, {(PRIMARY_PATH, 0): UNREAD}),
        (FILES, {PRIMARY_PATH: UNREAD}, {}),
        ({BACKUP_PATH: BACKUP}, {}, {}),
        ({f"{PRIMARY_PATH}/X": b"", BACKUP_PATH: BACKUP}, {}, {}),
        (
            {PRIMARY_PATH: PRIMARY_OF_ANOTHER_KIND, BACKUP_PATH: BACKUP},
            {},
            {},
        ),
    ],
    ids=[
        "primary's first sector unread",
        "primary's size unread",
        "no primary",
        "primary a directory",
        "primary of another kind",
    ],
)
def test_ifo_reads_from_the_backup_if_the_primary_cant_be_used(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
    sector_errors: dict[tuple[str, int], UnreadError | DiscFormatError],
) -> None:
    ifo = read_ifo(files=files, errors=errors, sector_errors=sector_errors)
    assert read_whole(ifo) == BACKUP
    assert ifo.used_backup


@pytest.mark.parametrize(
    "data",
    [b"", SIGNATURE[:-1]],
    ids=["empty", "shorter than its signature"],
)
def test_ifo_raises_for_a_copy_shorter_than_its_signature(data: bytes) -> None:
    message = rf"^'{PRIMARY_PATH}' starts with {data!a} \("
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_ifo({PRIMARY_PATH: data})


@pytest.mark.parametrize(
    ("primary", "backup"),
    [(PRIMARY, SHORTER_BACKUP), (SHORTER_BACKUP, BACKUP)],
    ids=["backup smaller", "backup larger"],
)
def test_ifo_has_no_spare_if_the_copies_differ_in_size(
    caplog: pytest.LogCaptureFixture,
    primary: bytes,
    backup: bytes,
) -> None:
    # The two files aren't copies of each other, so the backup copy can't give
    # the primary copy's second sector: the primary copy is read alone.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            files={PRIMARY_PATH: primary, BACKUP_PATH: backup},
            sector_errors={(PRIMARY_PATH, 1): UNREAD},
        )
    assert ifo.size_bytes == len(primary)
    assert caplog.messages == [
        (
            f"{BACKUP_PATH} ({len(backup)} bytes) can't stand in for "
            f"{PRIMARY_PATH} ({len(primary)} bytes)"
        ),
    ]
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD


def test_ifo_has_no_spare_if_the_chosen_backup_differs_in_size(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The primary copy's first sector wasn't read, so the backup copy is chosen,
    # and the primary copy can't stand in for it.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            files={PRIMARY_PATH: PRIMARY, BACKUP_PATH: SHORTER_BACKUP},
            sector_errors={
                (PRIMARY_PATH, 0): UNREAD,
                (BACKUP_PATH, 1): UNREAD_LATER,
            },
        )
    assert ifo.used_backup
    assert ifo.size_bytes == len(SHORTER_BACKUP)
    assert caplog.messages == [
        f"{PRIMARY_PATH} can't be checked ({UNREAD})",
        (
            f"{PRIMARY_PATH} ({len(PRIMARY)} bytes) can't stand in for "
            f"{BACKUP_PATH} ({len(SHORTER_BACKUP)} bytes)"
        ),
    ]
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD_LATER


def test_ifo_uses_the_backup_if_the_primary_is_too_large_to_read(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Only the primary copy is larger than the limit, so only it can't be used.
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(SHORTER_BACKUP),
    )
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo({PRIMARY_PATH: PRIMARY, BACKUP_PATH: SHORTER_BACKUP})
    assert ifo.used_backup
    assert read_whole(ifo) == SHORTER_BACKUP
    assert caplog.messages == [
        (
            f"{PRIMARY_PATH} can't be used ('{PRIMARY_PATH}' is {len(PRIMARY)} "
            f"bytes (at most {len(SHORTER_BACKUP)} bytes allowed))"
        ),
    ]


def test_ifo_raises_file_not_found_without_either_copy() -> None:
    message = r"^no file 'VIDEO_TS/VIDEO_TS\.IFO' or 'VIDEO_TS/VIDEO_TS\.BUP'$"
    with pytest.raises(FileNotFoundError, match=message):
        # It raises, so there is no result to use.
        _ = read_ifo({"VIDEO_TS/VTS_01_0.IFO": PRIMARY})


def test_ifo_raises_file_not_found_if_both_copies_are_directories() -> None:
    files = {f"{PRIMARY_PATH}/X": PRIMARY, f"{BACKUP_PATH}/X": BACKUP}
    with pytest.raises(FileNotFoundError):
        # It raises, so there is no result to use.
        _ = read_ifo(files)


def test_ifo_raises_if_neither_copy_starts_with_the_signature(
    caplog: pytest.LogCaptureFixture,
) -> None:
    files = {
        PRIMARY_PATH: PRIMARY_OF_ANOTHER_KIND,
        BACKUP_PATH: make_ifo(marker=b"BACKUP", signature=b"NOT AN IFO!!"),
    }
    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(
            DiscFormatError,
            match=(
                rf"^'{PRIMARY_PATH}' starts with b'DVDVIDEO-VTS' "
                rf"\(b'{SIGNATURE.decode()}' required\)$"
            ),
        ),
    ):
        # It raises, so there is no result to use.
        _ = read_ifo(files)
    assert caplog.messages == [
        (
            f"{PRIMARY_PATH} can't be used ('{PRIMARY_PATH}' starts with "
            f"b'DVDVIDEO-VTS' ({SIGNATURE!a} required))"
        ),
        (
            f"{BACKUP_PATH} can't be used ('{BACKUP_PATH}' starts with "
            f"b'NOT AN IFO!!' ({SIGNATURE!a} required))"
        ),
    ]


def test_ifo_raises_if_both_copies_are_too_large_to_read(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(PRIMARY) - 1,
    )
    message = (
        rf"^'{PRIMARY_PATH}' is {len(PRIMARY)} bytes "
        rf"\(at most {len(PRIMARY) - 1} bytes allowed\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_ifo()


@pytest.mark.parametrize(
    "unread_path",
    [BACKUP_PATH, PRIMARY_PATH],
    ids=["backup's size unread", "primary's size unread"],
)
def test_ifo_raises_unread_if_the_other_copy_is_too_large(
    monkeypatch: pytest.MonkeyPatch,
    unread_path: str,
) -> None:
    # Reading the disc again may give the unread size, and that copy may then be
    # used.
    monkeypatch.setattr(
        "disc_badger.disc.file_source.READ_MAX_SIZE_BYTES",
        len(PRIMARY) - 1,
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_ifo(errors={unread_path: UNREAD})
    assert error_info.value is UNREAD


@pytest.mark.parametrize(
    ("files", "errors", "sector_errors"),
    [
        (
            {PRIMARY_PATH: PRIMARY_OF_ANOTHER_KIND, BACKUP_PATH: BACKUP},
            {},
            {(BACKUP_PATH, 0): UNREAD},
        ),
        (FILES, {PRIMARY_PATH: NOT_VALID}, {(BACKUP_PATH, 0): UNREAD}),
        (
            FILES,
            {},
            {(PRIMARY_PATH, 0): UNREAD, (BACKUP_PATH, 0): UNREAD_LATER},
        ),
        (FILES, {PRIMARY_PATH: UNREAD, BACKUP_PATH: UNREAD_LATER}, {}),
        ({PRIMARY_PATH: PRIMARY}, {}, {(PRIMARY_PATH, 0): UNREAD}),
        (
            {PRIMARY_PATH: PRIMARY, BACKUP_PATH: BACKUP_OF_ANOTHER_KIND},
            {},
            {(PRIMARY_PATH, 0): UNREAD},
        ),
        (FILES, {BACKUP_PATH: UNREAD_LATER}, {(PRIMARY_PATH, 0): UNREAD}),
        ({BACKUP_PATH: BACKUP}, {}, {(BACKUP_PATH, 0): UNREAD}),
    ],
    ids=[
        "primary of another kind",
        "primary's size not valid",
        "both first sectors unread",
        "both sizes unread",
        "primary's first sector unread, no backup",
        "primary's first sector unread, backup of another kind",
        "primary's first sector unread, backup's size unread",
        "no primary, backup's first sector unread",
    ],
)
def test_ifo_raises_the_first_unread_sector_if_no_copy_can_be_chosen(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
    sector_errors: dict[tuple[str, int], UnreadError | DiscFormatError],
) -> None:
    # Reading the disc again may give the sector, and the copy may then be used.
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_ifo(files=files, errors=errors, sector_errors=sector_errors)
    assert error_info.value is UNREAD


def test_ifo_raises_the_primarys_error_before_the_backups() -> None:
    # The backup copy's size is read before the primary copy's first sector, but
    # the primary copy's error is raised.
    message = rf"^'{PRIMARY_PATH}' starts with "
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = read_ifo(
            files={PRIMARY_PATH: PRIMARY_OF_ANOTHER_KIND, BACKUP_PATH: BACKUP},
            errors={BACKUP_PATH: NOT_VALID},
        )


################################################################################
# Reading sectors
################################################################################


def test_ifo_reads_a_range_from_the_primary_copy() -> None:
    ifo = read_ifo()
    data = ifo.read_range(
        offset=SECTOR_SIZE_BYTES - 10,
        size_bytes=SECTOR_SIZE_BYTES + 20,
    )
    assert data == PRIMARY[SECTOR_SIZE_BYTES - 10 : 2 * SECTOR_SIZE_BYTES + 10]


def test_ifo_reads_a_sector_from_the_backup_if_the_primarys_is_unread() -> None:
    ifo = read_ifo(sector_errors={(PRIMARY_PATH, 1): UNREAD})
    first = ifo.read_range(
        offset=0,
        size_bytes=1,
    )
    assert first == SIGNATURE[:1]
    assert not ifo.used_backup
    assert read_whole(ifo) == PRIMARY_WITH_BACKUPS_SECOND
    assert ifo.used_backup


def test_ifo_reads_a_sector_from_the_backup_if_the_primarys_isnt_valid() -> (
    None
):
    ifo = read_ifo(sector_errors={(PRIMARY_PATH, 1): NOT_VALID})
    assert read_whole(ifo) == PRIMARY_WITH_BACKUPS_SECOND
    assert ifo.used_backup


@pytest.mark.parametrize(
    "first_sector_error",
    [UNREAD, NOT_VALID],
    ids=["primary's first sector unread", "primary's first sector not valid"],
)
def test_ifo_reads_a_sector_from_the_primary_if_the_backups_is_unread(
    first_sector_error: UnreadError | DiscFormatError,
) -> None:
    # The primary copy's first sector couldn't be had, so the backup copy is
    # chosen, and the primary copy stands in for the backup's sector that wasn't
    # read.
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 0): first_sector_error,
            (BACKUP_PATH, 2): UNREAD_LATER,
        },
    )
    assert read_whole(ifo) == (
        take_sectors(data=BACKUP, first_index=0, last_index=1)
        + take_sectors(data=PRIMARY, first_index=2, last_index=2)
    )
    assert ifo.used_backup


def test_ifo_logs_a_sector_from_the_spare_once(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ifo = read_ifo(sector_errors={(PRIMARY_PATH, 1): UNREAD})
    with caplog.at_level(logging.DEBUG):
        assert read_whole(ifo) == PRIMARY_WITH_BACKUPS_SECOND
        assert read_whole(ifo) == PRIMARY_WITH_BACKUPS_SECOND
    assert caplog.messages == [
        f"sector 1 of {PRIMARY_PATH} read from {BACKUP_PATH} ({UNREAD})",
    ]


@pytest.mark.parametrize(
    ("files", "errors"),
    [
        (
            {PRIMARY_PATH: PRIMARY_OF_ANOTHER_KIND, BACKUP_PATH: BACKUP},
            {},
        ),
        (FILES, {PRIMARY_PATH: NOT_VALID}),
    ],
    ids=["primary of another kind", "primary's size not valid"],
)
def test_ifo_doesnt_read_from_a_copy_ruled_out(
    files: dict[str, bytes],
    errors: dict[str, UnreadError | DiscFormatError],
) -> None:
    # The primary copy isn't a copy of this IFO, or its size isn't known, so it
    # can't stand in for the backup's sector that wasn't read.
    ifo = read_ifo(
        files=files,
        errors=errors,
        sector_errors={(BACKUP_PATH, 1): UNREAD},
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD


@pytest.mark.parametrize(
    ("primary_error", "backup_error", "raised"),
    [
        (UNREAD, UNREAD_LATER, UNREAD),
        (NOT_VALID, UNREAD, UNREAD),
        (UNREAD, NOT_VALID, UNREAD),
    ],
    ids=["both unread", "primary's not valid", "backup's not valid"],
)
def test_ifo_raises_an_unread_sector_neither_copy_gives(
    primary_error: UnreadError | DiscFormatError,
    backup_error: UnreadError | DiscFormatError,
    raised: UnreadError,
) -> None:
    # Reading the disc again may give the sector.
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 1): primary_error,
            (BACKUP_PATH, 1): backup_error,
        },
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is raised


def test_ifo_raises_the_chosen_copys_error_if_neither_sector_is_valid() -> None:
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 1): NOT_VALID,
            (BACKUP_PATH, 1): ALSO_NOT_VALID,
        },
    )
    with pytest.raises(DiscFormatError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is NOT_VALID


def test_ifo_raises_a_sector_neither_copy_gives_if_the_backup_is_chosen() -> (
    None
):
    # The primary copy's first sector wasn't read, so the backup copy is chosen,
    # and the primary copy is its spare.
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 0): UNREAD,
            (PRIMARY_PATH, 1): UNREAD_LATER,
            (BACKUP_PATH, 1): NOT_VALID,
        },
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD_LATER


def test_ifo_raises_a_sector_the_primary_cant_give_without_a_backup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        ifo = read_ifo(
            files={PRIMARY_PATH: PRIMARY},
            sector_errors={(PRIMARY_PATH, 1): UNREAD},
        )
    assert caplog.messages == [f"no file {BACKUP_PATH}"]
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD


def test_ifo_raises_a_sector_the_primary_cant_give_if_the_backups_size_unread(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The backup copy's size is read when the IFO is opened, and logged then.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            errors={BACKUP_PATH: UNREAD_LATER},
            sector_errors={(PRIMARY_PATH, 1): UNREAD},
        )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD
    assert caplog.messages == [f"{BACKUP_PATH} can't be used ({UNREAD_LATER})"]


def test_ifo_has_no_spare_if_the_backup_is_of_another_kind(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The backup copy is checked, and ruled out, when the IFO is opened.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            files={PRIMARY_PATH: PRIMARY, BACKUP_PATH: BACKUP_OF_ANOTHER_KIND},
            sector_errors={(PRIMARY_PATH, 1): UNREAD},
        )
    assert caplog.messages == [
        (
            f"{BACKUP_PATH} can't be used ('{BACKUP_PATH}' starts with "
            f"{OTHER_SIGNATURE!a} ({SIGNATURE!a} required))"
        ),
    ]
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert error_info.value is UNREAD


@pytest.mark.parametrize(
    "first_sector_error",
    [UNREAD_LATER, NOT_VALID],
    ids=["backup's first sector unread", "backup's first sector not valid"],
)
def test_ifo_reads_a_sector_from_the_backup_if_its_first_sector_cant_be_had(
    caplog: pytest.LogCaptureFixture,
    first_sector_error: UnreadError | DiscFormatError,
) -> None:
    # The backup copy's first sector couldn't be had, which doesn't rule it out
    # as the spare.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            sector_errors={
                (PRIMARY_PATH, 1): UNREAD,
                (BACKUP_PATH, 0): first_sector_error,
            },
        )
        whole = read_whole(ifo)
    assert whole == PRIMARY_WITH_BACKUPS_SECOND
    assert ifo.used_backup
    assert caplog.messages == [
        f"{BACKUP_PATH} can't be checked ({first_sector_error})",
    ]


def test_ifo_checks_the_backup_once_when_opened(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The backup copy is checked, and its unread first sector logged, when the
    # IFO is opened. Two sectors read from it later, by separate calls, log
    # nothing more.
    with caplog.at_level(logging.WARNING):
        ifo = read_ifo(
            sector_errors={
                (PRIMARY_PATH, 1): UNREAD,
                (PRIMARY_PATH, 2): UNREAD,
                (BACKUP_PATH, 0): UNREAD_LATER,
            },
        )
        assert caplog.messages == [
            f"{BACKUP_PATH} can't be checked ({UNREAD_LATER})",
        ]
        sectors = [
            ifo.read_range(
                offset=index * SECTOR_SIZE_BYTES,
                size_bytes=1,
            )
            for index in (1, 2)
        ]
    assert sectors == [
        take_sectors(data=BACKUP, first_index=index, last_index=index)[:1]
        for index in (1, 2)
    ]
    assert caplog.messages == [
        f"{BACKUP_PATH} can't be checked ({UNREAD_LATER})",
    ]


def test_ifo_reads_an_ifo_of_whole_sectors() -> None:
    ifo_data = take_sectors(data=PRIMARY, first_index=0, last_index=1)
    ifo = read_ifo({PRIMARY_PATH: ifo_data})
    assert read_whole(ifo) == ifo_data


def test_ifo_reads_a_sector_from_the_backup_on_a_real_volume() -> None:
    # Make the sector holding the primary copy's second sector unread on the
    # disc, found by its marker.
    sectors = make_udf_sectors_with_files(FILES)
    second = take_sectors(data=PRIMARY, first_index=1, last_index=1)
    [unread_lba] = [
        lba
        for lba, sector in sectors.items()
        if sector.startswith(second[: len(b"PRIMARY") + 1])
    ]
    source = make_sector_source(sectors=sectors, unread=(unread_lba,))
    ifo = IfoFile(
        file_source=FileSourceUdf(UdfFileSystem(source)),
        name="VIDEO_TS",
    )
    assert read_whole(ifo) == PRIMARY_WITH_BACKUPS_SECOND

    # Each sector is asked for once, the unread one too.
    reads_before = len(source.reads)
    _ = read_whole(ifo)
    assert len(source.reads) == reads_before


def test_ifo_reads_the_chosen_copys_first_sector_once() -> None:
    # The first sector is read when the IFO is opened, and kept.
    source = make_sector_source(sectors=make_udf_sectors_with_files(FILES))
    ifo = IfoFile(
        file_source=FileSourceUdf(UdfFileSystem(source)),
        name="VIDEO_TS",
    )
    reads_before = len(source.reads)
    first = ifo.read_range(
        offset=0,
        size_bytes=1,
    )
    assert first == SIGNATURE[:1]
    assert len(source.reads) == reads_before


@pytest.mark.parametrize(
    "files",
    [FILES, {PRIMARY_PATH: PRIMARY}],
    ids=["with a backup", "without a backup"],
)
def test_ifo_asks_once_for_a_sector_neither_copy_gives(
    files: dict[str, bytes],
) -> None:
    # Make the sectors holding the second sector of each copy unread on the
    # disc, found by their markers.
    sectors = make_udf_sectors_with_files(files)
    unread_lbas = tuple(
        lba
        for lba, sector in sectors.items()
        if sector.startswith((b"PRIMARY\x01", b"BACKUP\x01"))
    )
    assert len(unread_lbas) == len(files)
    source = make_sector_source(sectors=sectors, unread=unread_lbas)
    ifo = IfoFile(
        file_source=FileSourceUdf(UdfFileSystem(source)),
        name="VIDEO_TS",
    )
    with pytest.raises(UnreadError) as first_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)

    # Reading it again raises the same error, without asking the disc again.
    reads_before = len(source.reads)
    with pytest.raises(UnreadError) as second_info:
        # It raises, so there is no result to use.
        _ = read_whole(ifo)
    assert second_info.value is first_info.value
    assert len(source.reads) == reads_before


################################################################################
# Ranges
################################################################################


def test_ifo_refuses_a_range_past_its_end() -> None:
    # Only the disc's structures can put a range there.
    ifo = read_ifo()
    message = (
        rf"^the range of 2 bytes at {len(PRIMARY) - 1} isn't all in "
        rf"'{PRIMARY_PATH}' \(it's {len(PRIMARY)} bytes\)$"
    )
    with pytest.raises(DiscFormatError, match=message):
        # It raises, so there is no result to use.
        _ = ifo.read_range(
            offset=len(PRIMARY) - 1,
            size_bytes=2,
        )


@pytest.mark.parametrize(
    ("offset", "size_bytes", "message"),
    [
        (-1, 1, r"^the range's offset is -1 \(0 or more required\)$"),
        (0, -1, r"^the range's size is -1 bytes \(0 or more required\)$"),
    ],
    ids=["negative offset", "negative size"],
)
def test_ifo_refuses_a_negative_range(
    offset: int,
    size_bytes: int,
    message: str,
) -> None:
    # The disc's fields are never negative, so only a bug can give one.
    ifo = read_ifo()
    with pytest.raises(ValueError, match=message):
        # It raises, so there is no result to use.
        _ = ifo.read_range(
            offset=offset,
            size_bytes=size_bytes,
        )


def test_ifo_reads_an_empty_range_at_its_end() -> None:
    ifo = read_ifo()
    data = ifo.read_range(
        offset=len(PRIMARY),
        size_bytes=0,
    )
    assert data == b""


################################################################################
# Tables
################################################################################

# How many bytes a test reads as a table: a sector's marker and index, as
# `make_ifo` writes them.
MARKER_SIZE_BYTES = 8


def read_marker(
    ifo: IfoFile,
    index: int,
    invalid_markers: tuple[bytes, ...] = (b"PRIMARY",),
) -> bytes:
    """Return what sector `index` of `ifo` starts with, read as a table.

    Args:
        ifo: The IFO file.
        index: The sector's index in the IFO, from 0.
        invalid_markers: The markers of a table that isn't valid.

    Raises:
        DiscFormatError: If the sector starts with one of `invalid_markers`.
    """
    marker = ifo.read_range(
        offset=index * SECTOR_SIZE_BYTES,
        size_bytes=MARKER_SIZE_BYTES,
    )
    if marker.startswith(invalid_markers):
        message = f"sector {index} starts with {marker!a}"
        raise DiscFormatError(message)
    return marker


def test_ifo_reads_a_valid_table_without_the_backup(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # If read, the backup copy's second sector raises.
    ifo = read_ifo(sector_errors={(BACKUP_PATH, 1): UNREAD})
    with caplog.at_level(logging.WARNING):
        table = ifo.read_table(
            lambda: read_marker(ifo=ifo, index=1, invalid_markers=()),
        )
    assert table == b"PRIMARY\x01"
    assert not ifo.used_backup
    assert caplog.messages == []


def test_ifo_reads_a_table_from_the_backup_if_the_primarys_isnt_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ifo = read_ifo()
    with caplog.at_level(logging.WARNING):
        table = ifo.read_table(lambda: read_marker(ifo=ifo, index=1))
    assert table == b"BACKUP\x01-"
    assert ifo.used_backup
    assert caplog.messages == [
        (
            f"a table in {PRIMARY_PATH} is read from {BACKUP_PATH} instead "
            r"(sector 1 starts with b'PRIMARY\x01')"
        ),
    ]

    # Reads after it read the primary copy first again.
    assert read_whole(ifo) == PRIMARY


def test_ifo_reads_a_sector_of_the_backups_table_from_the_primary() -> None:
    # The backup copy's table goes on to sector 2, which the backup copy can't
    # give, and the primary copy's table never reached.
    ifo = read_ifo(sector_errors={(BACKUP_PATH, 2): UNREAD})

    def read() -> bytes:
        first = read_marker(ifo=ifo, index=1)
        return first + read_marker(ifo=ifo, index=2, invalid_markers=())

    assert ifo.read_table(read) == b"BACKUP\x01-" + b"PRIMARY\x02"


def test_ifo_raises_the_primarys_error_if_neither_table_is_valid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    ifo = read_ifo()
    message = r"^sector 1 starts with b'PRIMARY\\x01'$"
    with (
        caplog.at_level(logging.DEBUG),
        pytest.raises(DiscFormatError, match=message),
    ):
        # It raises, so there is no result to use.
        _ = ifo.read_table(
            lambda: read_marker(
                ifo=ifo,
                index=1,
                invalid_markers=(b"PRIMARY", b"BACKUP"),
            ),
        )
    assert caplog.messages == [
        (
            f"a table in {PRIMARY_PATH} can't be read from {BACKUP_PATH} "
            r"either (sector 1 starts with b'BACKUP\x01-')"
        ),
    ]

    # The backup copy gave a sector read, but its table wasn't used.
    assert not ifo.used_backup


def test_ifo_raises_unread_if_the_backups_table_needs_an_unread_sector() -> (
    None
):
    # The backup copy's table goes on to sector 2, which neither copy gives.
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 2): UNREAD,
            (BACKUP_PATH, 2): UNREAD_LATER,
        },
    )

    def read() -> bytes:
        first = read_marker(ifo=ifo, index=1)
        return first + read_marker(ifo=ifo, index=2, invalid_markers=())

    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = ifo.read_table(read)
    assert error_info.value is UNREAD_LATER
    assert not ifo.used_backup


def test_ifo_doesnt_count_a_spare_sector_of_a_table_not_used() -> None:
    # The backup copy stands in for the primary copy's sector 1, but neither
    # copy's table is valid.
    ifo = read_ifo(sector_errors={(PRIMARY_PATH, 1): UNREAD})
    with pytest.raises(DiscFormatError):
        # It raises, so there is no result to use.
        _ = ifo.read_table(
            lambda: read_marker(ifo=ifo, index=1, invalid_markers=(b"BACKUP",)),
        )
    assert not ifo.used_backup


def test_ifo_doesnt_count_a_spare_sector_of_a_table_left_unread() -> None:
    # The backup copy stands in for the primary copy's sector 1, but neither
    # copy gives sector 2.
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 1): UNREAD,
            (PRIMARY_PATH, 2): UNREAD,
            (BACKUP_PATH, 2): UNREAD_LATER,
        },
    )

    def read() -> bytes:
        first = read_marker(ifo=ifo, index=1, invalid_markers=())
        return first + read_marker(ifo=ifo, index=2, invalid_markers=())

    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = ifo.read_table(read)
    assert not ifo.used_backup


@pytest.mark.parametrize(
    ("files", "sector_errors"),
    [
        ({PRIMARY_PATH: PRIMARY_OF_ANOTHER_KIND, BACKUP_PATH: BACKUP}, {}),
        (FILES, {(PRIMARY_PATH, 0): UNREAD}),
        ({PRIMARY_PATH: PRIMARY}, {}),
        ({PRIMARY_PATH: PRIMARY, BACKUP_PATH: BACKUP + b"-"}, {}),
    ],
    ids=[
        "backup chosen alone",
        "backup chosen, primary its spare",
        "no backup",
        "backup of another size",
    ],
)
def test_ifo_reads_a_table_once_without_a_backup_to_stand_in(
    files: dict[str, bytes],
    sector_errors: dict[tuple[str, int], UnreadError | DiscFormatError],
) -> None:
    ifo = read_ifo(files=files, sector_errors=sector_errors)
    call_count = 0

    def read() -> bytes:
        nonlocal call_count
        call_count += 1
        return read_marker(
            ifo=ifo,
            index=1,
            invalid_markers=(b"PRIMARY", b"BACKUP"),
        )

    with pytest.raises(DiscFormatError):
        # It raises, so there is no result to use.
        _ = ifo.read_table(read)
    assert call_count == 1


def test_ifo_passes_up_an_unread_sector_from_the_first_read() -> None:
    # Only a table that isn't valid is read again.
    ifo = read_ifo(
        sector_errors={
            (PRIMARY_PATH, 1): UNREAD,
            (BACKUP_PATH, 1): UNREAD_LATER,
        },
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = ifo.read_table(lambda: read_marker(ifo=ifo, index=1))
    assert error_info.value is UNREAD


def read_ifo_from_a_disc(
    unread_markers: tuple[bytes, ...],
) -> tuple[IfoFile, SectorSourceFake]:
    """Return `VIDEO_TS`'s IFO file from a disc holding `FILES`, and the disc.

    Args:
        unread_markers: The markers of the copies' sectors the disc doesn't
            give, each with its index, as `make_ifo` writes them.
    """
    sectors = make_udf_sectors_with_files(FILES)
    unread_lbas = tuple(
        lba
        for lba, sector in sectors.items()
        if sector.startswith(unread_markers)
    )
    assert len(unread_lbas) == len(unread_markers)
    source = make_sector_source(sectors=sectors, unread=unread_lbas)
    ifo = IfoFile(
        file_source=FileSourceUdf(UdfFileSystem(source)),
        name="VIDEO_TS",
    )
    return ifo, source


@pytest.mark.parametrize(
    "sector_errors",
    [{}, {(PRIMARY_PATH, 2): UNREAD, (BACKUP_PATH, 2): UNREAD_LATER}],
    ids=["neither table valid", "backup's table unread"],
)
def test_ifo_reads_the_primary_first_after_a_table_read_again_raises(
    sector_errors: dict[tuple[str, int], UnreadError | DiscFormatError],
) -> None:
    # The backup copy's table goes on to sector 2, which isn't valid either, or
    # which neither copy gives.
    ifo = read_ifo(sector_errors=sector_errors)

    def read() -> bytes:
        first = read_marker(ifo=ifo, index=1)
        return first + read_marker(
            ifo=ifo,
            index=2,
            invalid_markers=(b"BACKUP",),
        )

    with pytest.raises((UnreadError, DiscFormatError)):
        # It raises, so there is no result to use.
        _ = ifo.read_table(read)
    second = ifo.read_range(
        offset=SECTOR_SIZE_BYTES,
        size_bytes=MARKER_SIZE_BYTES,
    )
    assert second == b"PRIMARY\x01"


@pytest.mark.parametrize(
    ("unread_marker", "table"),
    [
        (b"BACKUP\x02", b"BACKUP\x01-" + b"PRIMARY\x02"),
        (b"PRIMARY\x02", b"BACKUP\x01-" + b"BACKUP\x02-"),
    ],
    ids=["backup's third sector unread", "primary's third sector unread"],
)
def test_ifo_asks_once_for_each_sector_of_a_table_read_again(
    unread_marker: bytes,
    table: bytes,
) -> None:
    ifo, source = read_ifo_from_a_disc(unread_markers=(unread_marker,))

    # The table's third sector is read before its second is checked, so a copy
    # has given it, or failed to, before the table is read again.
    def read() -> bytes:
        third = read_marker(ifo=ifo, index=2, invalid_markers=())
        return read_marker(ifo=ifo, index=1) + third

    # No sector is asked for twice, the copies' first sectors, read when the IFO
    # was opened, included.
    assert ifo.read_table(read) == table
    lbas = [lba for lba, _ in source.reads]
    assert len(lbas) == len(set(lbas))

    # Reading the table again asks the disc for nothing.
    reads_before = len(source.reads)
    assert ifo.read_table(read) == table
    assert len(source.reads) == reads_before


def test_ifo_asks_once_for_a_sector_neither_copy_gives_in_a_table() -> None:
    # The backup copy's table goes on to sector 2, which neither copy gives.
    ifo, source = read_ifo_from_a_disc(
        unread_markers=(b"PRIMARY\x02", b"BACKUP\x02"),
    )

    def read() -> bytes:
        first = read_marker(ifo=ifo, index=1)
        return first + read_marker(ifo=ifo, index=2, invalid_markers=())

    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = ifo.read_table(read)

    # Reading the table again asks the disc for nothing.
    reads_before = len(source.reads)
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = ifo.read_table(read)
    assert len(source.reads) == reads_before
