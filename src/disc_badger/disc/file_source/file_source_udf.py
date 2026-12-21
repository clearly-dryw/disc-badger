# SPDX-License-Identifier: GPL-3.0-or-later
"""`FileSourceUdf`: the files in a disc's UDF file system."""

from dataclasses import dataclass
from typing import override

from disc_badger.disc import udf
from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.file_source import READ_FILE_MAX_SIZE_BYTES, FileSource
from disc_badger.disc.paths import split_path
from disc_badger.disc.udf import (
    UdfBlockAddress,
    UdfDirectoryEntry,
    UdfFileEntry,
    UdfFileSystem,
)


@dataclass
class _Directory:
    """A directory's entries, found by name."""

    entries: dict[str, UdfDirectoryEntry]
    """Its entries, each by its name, case folded, in the directory's order."""
    partly_parsed: bool
    """Whether a FID that isn't valid ended the list early.

    Any name may then be among the entries missing.
    """


@dataclass(frozen=True)
class _FileLocation:
    """Where a file named by a path is."""

    address: UdfBlockAddress
    """Where its File Entry is."""
    path: str
    """Its path from the root directory, with the names as recorded."""


class FileSourceUdf(FileSource):
    """The files in a disc's UDF file system.

    Each directory is read the first time a path needs it, and kept for the
    next.
    """

    def __init__(self, file_system: UdfFileSystem) -> None:
        """Make a file source of the files in `file_system`."""
        self._file_system = file_system
        # Each directory read, by where its File Entry is.
        self._directories: dict[UdfBlockAddress, _Directory] = {}

    def _read_file_entry(self, address: UdfBlockAddress) -> UdfFileEntry:
        """Return what the File Entry at `address` says about its file.

        Raise UnreadError if a sector it needs wasn't read, or DiscFormatError
        if the structures it needs aren't valid, including a root directory's
        File Entry that isn't a directory's.
        """
        # Read the File Entry. If it's the root directory's, check it's a
        # directory's: a volume whose root isn't one has no files.
        file_entry = self._file_system.read_file_entry(address)
        if address == self._file_system.root_address:
            file_entry.check_file_type(
                udf.FileType.DIRECTORY,
                description="the root directory's File Entry",
            )
        return file_entry

    def _read_directory(self, location: _FileLocation) -> _Directory | None:
        """Return the directory at `location`.

        None if the file there isn't a directory. Raise UnreadError if a sector
        it needs wasn't read, or DiscFormatError if the structures it needs
        aren't valid.
        """
        # If the directory was read already, use it.
        directory = self._directories.get(location.address)
        if directory is not None:
            return directory

        # Read its File Entry, and check it's a directory's.
        file_entry = self._read_file_entry(location.address)
        if file_entry.file_type != udf.FileType.DIRECTORY:
            return None

        # Read its entries, and keep them for the next path. Their names are
        # unique once case folded, as reading the directory skips any that
        # aren't.
        udf_directory = self._file_system.read_directory(
            file_entry,
            location.path,
        )
        directory = _Directory(
            entries={
                entry.name.casefold(): entry for entry in udf_directory.entries
            },
            partly_parsed=udf_directory.partly_parsed,
        )
        self._directories[location.address] = directory
        return directory

    def _find(self, path: str) -> _FileLocation:
        """Return where the file at `path` is.

        Raise FileNotFoundError if nothing is at `path`, ValueError if it holds
        `.` or `..`, UnreadError if a sector it needs wasn't read, or
        DiscFormatError if the structures it needs aren't valid, including a
        partly parsed directory without the name the path gives.
        """
        # Descend from the root directory, one name at a time.
        not_found_message = f"no file or directory {path!a}"
        location = _FileLocation(
            address=self._file_system.root_address,
            path="/",
        )
        for name in split_path(path):
            # If the file isn't a directory, nothing is at `path`.
            directory = self._read_directory(location)
            if directory is None:
                raise FileNotFoundError(not_found_message)

            # If the directory doesn't hold the name but is partly parsed, the
            # name may be among the entries missing, so raise. If it was parsed
            # whole and doesn't hold the name, nothing is at `path`.
            entry = directory.entries.get(name.casefold())
            if entry is None and directory.partly_parsed:
                message = (
                    f"the directory {location.path!a} isn't valid to its end, "
                    f"so may hold {path!a}"
                )
                raise DiscFormatError(message)
            if entry is None:
                raise FileNotFoundError(not_found_message)

            # Step into the entry, naming it as recorded.
            location = _FileLocation(
                address=entry.address,
                path=location.path.rstrip("/") + "/" + entry.name,
            )
        return location

    @override
    def list_directory(self, path: str) -> tuple[str, ...]:
        """Return the names in the directory at `path`, in its order.

        A partly parsed directory lists the names found before the FID that
        isn't valid. Raise FileNotFoundError if nothing is at `path`,
        NotADirectoryError if it isn't a directory, ValueError if `path` holds
        `.` or `..`, UnreadError if a sector it needs wasn't read, or
        DiscFormatError if the structures it needs aren't valid, including a
        partly parsed directory on the way without the name `path` gives.
        """
        directory = self._read_directory(self._find(path))
        if directory is None:
            raise NotADirectoryError(f"{path!a} isn't a directory")
        return tuple(entry.name for entry in directory.entries.values())

    @override
    def is_directory(self, path: str) -> bool:
        """Return whether there's a directory at `path`.

        False if nothing is at `path`, or it isn't a directory. Raise ValueError
        if `path` holds `.` or `..`, UnreadError if a sector it needs wasn't
        read, or DiscFormatError if the structures it needs aren't valid,
        including a partly parsed directory on the way without the name `path`
        gives, as either may hide a directory.
        """
        # Find the file, and check whether its File Entry is a directory's. A
        # directory read already needs no check.
        try:
            location = self._find(path)
        except FileNotFoundError:
            return False
        if location.address in self._directories:
            return True
        file_entry = self._read_file_entry(location.address)
        return file_entry.file_type == udf.FileType.DIRECTORY

    @override
    def read_file(self, path: str) -> bytes:
        """Return the whole of the file at `path`.

        Raise FileNotFoundError if nothing is at `path`, IsADirectoryError if
        it's a directory, ValueError if `path` holds `.` or `..`, UnreadError if
        a sector it needs wasn't read, or DiscFormatError if the structures it
        needs aren't valid (including a partly parsed directory on the way
        without the name `path` gives), the file isn't a file of bytes, such as
        a symbolic link, or it holds more than READ_FILE_MAX_SIZE_BYTES.
        """
        # Find the file, and check it's a file of bytes, not too large to read
        # whole. A symbolic link holds the path it leads to, not the file's
        # data.
        file_entry = self._read_file_entry(self._find(path).address)
        if file_entry.file_type == udf.FileType.DIRECTORY:
            raise IsADirectoryError(f"{path!a} is a directory")
        file_entry.check_file_type(
            udf.FileType.FILE,
            description=f"the file {path!a}",
        )
        if file_entry.size_bytes > READ_FILE_MAX_SIZE_BYTES:
            message = (
                f"the file {path!a} holds {file_entry.size_bytes} bytes, more "
                f"than {READ_FILE_MAX_SIZE_BYTES}"
            )
            raise DiscFormatError(message)

        return self._file_system.read_file_range(
            file_entry,
            offset=0,
            size_bytes=file_entry.size_bytes,
        )
