# SPDX-License-Identifier: GPL-3.0-or-later
"""`read_title_vobs`: where a title set's video is on the disc."""

# A cell gives its sectors counted from the start of its title set's title VOBs.
# DVD-Video treats the title VOBs as one stretch of the disc's sectors, the
# files being windows onto it, so a pressed DVD records them back to back, and a
# player can find a cell from the IFO's sector numbers alone. So, as libdvdread
# does (`DVDOpenVOBUDF` in `src/dvd_reader.c`), the title VOBs are one run of
# sectors, starting at `VTS_01_1.VOB`'s first sector, as long as the files'
# sizes together, up to the first number that isn't there or can't be used. A
# file recorded anywhere else is logged, and its sectors are taken from the run
# all the same, as players take them.

import logging
import math
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.disc_unsupported_error import DiscUnsupportedError
from disc_badger.disc.dvd_video.ifo import VIDEO_TS_PATH
from disc_badger.disc.dvd_video.vts import make_vts_file_name
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.paths import split_path
from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES, SectorRange

_LOGGER = logging.getLogger(__name__)

# The most title VOBs a title set has: their names give the number in one digit,
# `VTS_01_1.VOB` to `VTS_01_9.VOB`.
_TITLE_VOB_MAX_NUMBER = 9


@dataclass(frozen=True)
class _TitleVob:
    """What the file system says about one of a title set's title VOBs.

    Attributes:
        path: The file's path.
        size_bytes: How many bytes the file holds.
        sector_ranges: The runs of the disc's sectors recorded for its data, at
            least one.
    """

    path: str
    size_bytes: int
    sector_ranges: tuple[SectorRange, ...]


@dataclass(frozen=True)
class TitleVobs:
    """Where a title set's title VOBs are on the disc.

    Attributes:
        sector_range: The run of the disc's sectors holding them, in the order a
            cell counts their sectors.
    """

    sector_range: SectorRange

    def holds_sectors(
        self,
        first_sector: int,
        last_sector: int,
    ) -> bool:
        """Return whether the title VOBs hold every one of some sectors.

        Args:
            first_sector: The first of the sectors, counted from the start of
                the title VOBs: 0 or more.
            last_sector: The last of them, counted likewise: at least
                `first_sector`.

        Raises:
            ValueError: If `first_sector` is negative, or `last_sector` is below
                it, a caller's bug.
        """
        if not (0 <= first_sector <= last_sector):
            message = (
                f"the sectors are {first_sector} to {last_sector} (a first "
                "sector of 0 or more, and a last sector at least the first, "
                "required)"
            )
            raise ValueError(message)
        return last_sector < self.sector_range.sector_count

    def find_sector_range(
        self,
        first_sector: int,
        last_sector: int,
    ) -> SectorRange:
        """Return the run of disc sectors holding some of the title VOBs'.

        Args:
            first_sector: The first of the sectors, counted from the start of
                the title VOBs: 0 or more.
            last_sector: The last of them, counted likewise: at least
                `first_sector`, and less than the title VOBs' sector count.

        Raises:
            ValueError: If `first_sector` is negative, `last_sector` is below
                it, or the sectors aren't all in the title VOBs, a caller's bug.
        """
        if not self.holds_sectors(
            first_sector=first_sector,
            last_sector=last_sector,
        ):
            message = (
                f"sectors {first_sector} to {last_sector} aren't all in the "
                f"title VOBs (they're {self.sector_range.sector_count} "
                "sectors)"
            )
            raise ValueError(message)
        return SectorRange(
            first_lba=self.sector_range.first_lba + first_sector,
            sector_count=last_sector - first_sector + 1,
        )


def list_title_vob_paths(title_set_number: int) -> list[str]:
    """Return the path of every title VOB a title set may have, in order.

    Args:
        title_set_number: The title set's number, from 1 to 99.
    """
    names = (
        make_vts_file_name(number=title_set_number, file_number=vob_number)
        for vob_number in range(1, _TITLE_VOB_MAX_NUMBER + 1)
    )
    return [f"{VIDEO_TS_PATH}/{name}.VOB" for name in names]


def _read_title_vob(
    file_source: FileSource,
    path: str,
) -> _TitleVob:
    """Return what the file system says about a title VOB.

    Args:
        file_source: The disc's files.
        path: The title VOB's path.

    Raises:
        FileNotFoundError: If nothing is at `path`.
        IsADirectoryError: If there's a directory at `path`.
        UnreadError: If a sector it needs wasn't read.
        DiscFormatError: If the structures it needs aren't valid, or the disc
            records none of the file's data.
        DiscUnsupportedError: If they say where its data is in a way Disc Badger
            doesn't support.
    """
    size_bytes = file_source.read_file_size_bytes(path)
    sector_ranges = file_source.read_file_sectors(path)

    # Raise for a title VOB with no recorded sectors, as libdvdread can't find
    # one: it finds a file by its first recorded sector.
    if not sector_ranges:
        message = f"the file {path!a} has no recorded sectors"
        raise DiscFormatError(message)
    return _TitleVob(
        path=path,
        size_bytes=size_bytes,
        sector_ranges=sector_ranges,
    )


def _log_missing_vob(
    file_source: FileSource,
    title_set_number: int,
    vob_number: int,
    error: FileNotFoundError | IsADirectoryError,
    paths_after: list[str],
) -> None:
    """Log the title VOBs left out after one that isn't there, if any.

    Args:
        file_source: The disc's files.
        title_set_number: The title set's number.
        vob_number: The number of the title VOB that isn't there, from 2.
        error: Why it isn't there: no file, or a directory, has its name.
        paths_after: The paths of the title VOBs after it.

    Raises:
        UnreadError: If a sector listing `VIDEO_TS` needs wasn't read.
        DiscFormatError: If the structures it needs aren't valid.
    """
    # Find the title VOBs after it that are there. Finding that it isn't there
    # read the whole directory, so listing it reads nothing more.
    names = {
        name.casefold() for name in file_source.list_directory(VIDEO_TS_PATH)
    }
    left_out = [
        path_after
        for path_after in paths_after
        if split_path(path_after)[-1].casefold() in names
    ]
    if not left_out:
        return
    _LOGGER.warning(
        "title set %d's title VOBs end before title VOB %d (%s), so %s %s left "
        "out",
        title_set_number,
        vob_number,
        error,
        ", ".join(f"{path_after!a}" for path_after in left_out),
        "is" if len(left_out) == 1 else "are",
    )


def _read_usable_vobs(
    file_source: FileSource,
    title_set_number: int,
) -> list[_TitleVob]:
    """Return a title set's title VOBs, up to the first that can't be used.

    Any title VOB left out after one that isn't there, and one that can't be
    used, are logged.

    Args:
        file_source: The disc's files.
        title_set_number: The title set's number, from 1 to 99.

    Returns:
        At least one title VOB, in number order.

    Raises:
        UnreadError: If a sector it needs wasn't read.
        DiscFormatError: If the first title VOB isn't there, or can't be used as
            its structures aren't valid.
        DiscUnsupportedError: If the first title VOB can't be used as its
            structures say where its data is in a way Disc Badger doesn't
            support.
    """
    paths = list_title_vob_paths(title_set_number)
    vobs: list[_TitleVob] = []
    for vob_number, path in enumerate(paths, start=1):
        # Read the title VOB. If it isn't there, or a directory has its name, as
        # for IFO files, the title VOBs end before it: where any later one's
        # sectors are counted from is unknown.
        try:
            vobs.append(_read_title_vob(file_source=file_source, path=path))
        except (FileNotFoundError, IsADirectoryError) as error:
            if not vobs:
                message = (
                    f"title set {title_set_number} has no title VOBs ({error})"
                )
                raise DiscFormatError(message) from error
            _log_missing_vob(
                file_source=file_source,
                title_set_number=title_set_number,
                vob_number=vob_number,
                error=error,
                paths_after=paths[vob_number:],
            )
            break

        # If it can't be used, the title VOBs end before it too.
        except (DiscFormatError, DiscUnsupportedError) as error:
            if not vobs:
                message = (
                    f"title set {title_set_number}'s first title VOB can't be "
                    f"used ({error})"
                )
                # Raise an error of the same type, so a caller can tell a title
                # VOB that isn't valid from one that isn't supported.
                raise type(error)(message) from error
            _LOGGER.warning(
                "title set %d's title VOBs end before title VOB %d (%s), so "
                "title VOB %d and any after it are left out",
                title_set_number,
                vob_number,
                error,
                vob_number,
            )
            break
    return vobs


def read_title_vobs(
    file_source: FileSource,
    title_set_number: int,
) -> TitleVobs:
    """Return where a title set's title VOBs are on the disc.

    Their data isn't read. They end at the first title VOB that isn't there or
    can't be used; any title VOB after it is left out, and logged. A title VOB
    recorded anywhere but straight after those before it, or whose size isn't a
    whole number of sectors, is logged too.

    Args:
        file_source: The disc's files.
        title_set_number: The title set's number, from 1 to 99.

    Raises:
        UnreadError: If a sector it needs wasn't read.
        DiscFormatError: If the first title VOB isn't there, or can't be used as
            its structures aren't valid.
        DiscUnsupportedError: If the first title VOB can't be used as its
            structures say where its data is in a way Disc Badger doesn't
            support.
    """
    # Read the title VOBs that can be used. The run starts at the first one's
    # first sector.
    vobs = _read_usable_vobs(
        file_source=file_source,
        title_set_number=title_set_number,
    )
    first_lba = vobs[0].sector_ranges[0].first_lba

    # Count each title VOB's sectors, a sector its data ends partway through
    # counted whole, as libdvdread counts it since release 7.1.0: the next file
    # starts in the sector after it, where UDF puts it. Log a size that isn't a
    # whole number of sectors, as the title VOBs are made of whole sectors, and
    # a title VOB not recorded where the run puts it.
    sector_count = 0
    for vob in vobs:
        vob_sector_count = math.ceil(vob.size_bytes / SECTOR_SIZE_BYTES)
        if vob.size_bytes % SECTOR_SIZE_BYTES:
            _LOGGER.warning(
                "the file %a is %d bytes (a whole number of %d-byte sectors "
                "required), so its last sector is counted whole",
                vob.path,
                vob.size_bytes,
                SECTOR_SIZE_BYTES,
            )
        vob_sector_range = SectorRange(
            first_lba=first_lba + sector_count,
            sector_count=vob_sector_count,
        )
        if vob.sector_ranges != (vob_sector_range,):
            _LOGGER.warning(
                "the file %a isn't recorded as one run in sectors %d to %d, "
                "where the title VOBs put it, so those sectors are read for it "
                "all the same",
                vob.path,
                vob_sector_range.first_lba,
                vob_sector_range.stop_lba - 1,
            )
        sector_count += vob_sector_count
    return TitleVobs(
        sector_range=SectorRange(
            first_lba=first_lba,
            sector_count=sector_count,
        ),
    )
