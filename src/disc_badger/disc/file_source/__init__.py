# SPDX-License-Identifier: GPL-3.0-or-later
"""File sources: where the parsers get a disc's files from, by path.

`FileSource` is the interface every file source follows. `FileSourceUdf` finds
the files in a disc's UDF file system, read through a sector source.
"""

from collections.abc import Sequence
from typing import Protocol

from disc_badger.disc.sector_source import SectorRange

__all__ = [
    "READ_MAX_SIZE_BYTES",
    "FileSource",
]

# Bound how much one call reads into memory, as a disc may hold any value. Only
# structure files' data is read through a file source, whole or a range at a
# time, and they're small: a DVD's IFO files, and a Blu-ray's playlist and clip
# information files, typically take a few kB, rarely more than a few MB. Their
# standards bound them only through the counts and 32-bit offsets they record,
# far beyond any real disc. The limit leaves plenty of room, and is still quick
# to read and small to hold. The video files are far larger, and are read as
# sectors instead.
#
# A file read whole has its size from the disc, so one over the limit is the
# disc's fault. A range has its size from the caller, which bounds any size it
# takes from the disc before asking, so a range over the limit is a caller's
# bug.
READ_MAX_SIZE_BYTES = 64 * 2**20  # 64 MiB
"""The most bytes one call to `read_file` or `read_file_range` returns."""


class FileSource(Protocol):
    """The files of one disc, wherever they come from.

    A source may find them in a disc's file system, read from the disc in a
    drive, a rip folder, or a disc image, or in a directory copied from a disc.
    Paths are as `disc.paths` describes them, and their names are compared
    ignoring case, so a path finds its file whatever case it's written in.
    """

    # Every implementation raises ValueError for a path holding `.` or `..`, a
    # caller's bug, as `split_path` does.

    def list_directory(self, path: str) -> tuple[str, ...]:
        """Return the names in the directory at `path`, in its order.

        Args:
            path: The directory's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            NotADirectoryError: If the file at `path` isn't a directory.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid.
        """
        ...

    def is_directory(self, path: str) -> bool:
        """Return whether there's a directory at `path`.

        Nothing at `path`, or a file there that isn't a directory, gives False.

        Args:
            path: The path to check. It may not hold the names `.` or `..`.

        Raises:
            UnreadError: If a sector it needs wasn't read, as that may hide a
                directory.
            DiscFormatError: If the structures it needs aren't valid, as that
                may hide a directory.
        """
        ...

    def is_file(self, path: str) -> bool:
        """Return whether there's a regular file at `path`.

        Nothing at `path`, or a directory or another kind of file there, such as
        a symbolic link, gives False.

        Args:
            path: The path to check. It may not hold the names `.` or `..`.

        Raises:
            UnreadError: If a sector it needs wasn't read, as that may hide a
                file.
            DiscFormatError: If the structures it needs aren't valid, as that
                may hide a file.
        """
        ...

    def prefetch_files(self, paths: Sequence[str]) -> None:
        """Read now what finding each file at `paths` takes, and keep it.

        This is only an optimization, to make reading faster overall by cutting
        the time the drive's head spends moving. A caller about to read files
        recorded far apart on the disc prefetches them first, so what finds
        them, typically recorded together, is read in one pass, rather than the
        head moving back to it before each file. A file that can't be found is
        skipped, left for the operation reading it to report. A source with
        nothing to read ahead, such as a directory on the computer, does
        nothing.

        Args:
            paths: The files' paths. None may hold the names `.` or `..`.
        """
        ...

    def read_file_size_bytes(self, path: str) -> int:
        """Return how many bytes the file at `path` holds, without reading them.

        It also gives the size of a file too large for `read_file`.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid.
        """
        ...

    def read_file(self, path: str) -> bytes:
        """Return the whole of the file at `path`.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, or the
                file holds more than `READ_MAX_SIZE_BYTES`.
        """
        ...

    def read_file_range(
        self,
        path: str,
        offset: int,
        size_bytes: int,
    ) -> bytes:
        """Return `size_bytes` of the file at `path`, from `offset` bytes in.

        Only the sectors of the file's data holding the range are read, so one
        outside it that wasn't read doesn't matter.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.
            offset: Where the range starts, in bytes from the start of the file:
                0 or more.
            size_bytes: How many bytes to read: 0 to `READ_MAX_SIZE_BYTES`, with
                the range all in the file.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid.
            ValueError: If the range isn't all in the file, or holds more than
                `READ_MAX_SIZE_BYTES`, a caller's bug.
        """
        ...

    def read_file_sectors(self, path: str) -> tuple[SectorRange, ...]:
        """Return the runs of the disc's sectors holding the file at `path`.

        The runs are in the file's order, each holding the sectors its part of
        the data needs; the data itself isn't read. Data the disc doesn't
        record, which reads as zeros, has no sectors, so is left out. A run
        starting where the one before it ends is merged into it.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, or don't
                say which sectors hold the file's data.
            DiscUnsupportedError: If they say it in a way Disc Badger doesn't
                support.
        """
        ...
