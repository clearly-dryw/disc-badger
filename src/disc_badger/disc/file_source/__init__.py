# SPDX-License-Identifier: GPL-3.0-or-later
"""File sources: where the parsers get a disc's files from, by path.

`FileSource` is the interface every file source follows. `FileSourceUdf` finds
the files in a disc's UDF file system, read through a sector source.
"""

from typing import Protocol

__all__ = [
    "READ_FILE_MAX_SIZE_BYTES",
    "FileSource",
]

# Bound the size of a file read whole, as the disc is untrusted input. Only
# structure files are read whole, and they're small: a DVD's IFO files, and a
# Blu-ray's playlist and clip information files, typically take a few kB, rarely
# more than a few MB. Their standards bound them only through the counts and
# 32-bit offsets they record, far beyond any real disc. The limit leaves plenty
# of room, and is still quick to read and small to hold. The video files are far
# larger, and aren't read whole.
READ_FILE_MAX_SIZE_BYTES = 64 * 2**20  # 64 MiB
"""The most bytes `FileSource.read_file` reads."""


class FileSource(Protocol):
    """The files of one disc, wherever they come from.

    A source may find them in a disc's file system, read from the disc in a
    drive, a rip folder, or a disc image, or in a folder copied from a disc.
    Paths are as `disc.paths` describes them, and their names are compared
    ignoring case, so a path finds its file whatever case it's written in.
    """

    def list_directory(self, path: str) -> tuple[str, ...]:
        """Return the names in the directory at `path`, in its order.

        Raise FileNotFoundError if nothing is at `path`, NotADirectoryError if
        it isn't a directory, ValueError if `path` holds `.` or `..`,
        UnreadError if a sector it needs wasn't read, or DiscFormatError if the
        structures it needs aren't valid.
        """
        ...

    def is_directory(self, path: str) -> bool:
        """Return whether there's a directory at `path`.

        False if nothing is at `path`, or it isn't a directory. Raise ValueError
        if `path` holds `.` or `..`, UnreadError if a sector it needs wasn't
        read, or DiscFormatError if the structures it needs aren't valid, as
        either may hide a directory.
        """
        ...

    def read_file(self, path: str) -> bytes:
        """Return the whole of the file at `path`.

        Raise FileNotFoundError if nothing is at `path`, IsADirectoryError if
        it's a directory, ValueError if `path` holds `.` or `..`, UnreadError if
        a sector it needs wasn't read, or DiscFormatError if the structures it
        needs aren't valid, or the file holds more than
        READ_FILE_MAX_SIZE_BYTES.
        """
        ...
