# SPDX-License-Identifier: GPL-3.0-or-later
"""`FileSourceUdf`: the files in a disc's UDF file system."""

from collections.abc import Sequence
from contextlib import suppress
from dataclasses import dataclass
from typing import override

from disc_badger.disc import file_source, udf
from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.paths import split_path
from disc_badger.disc.sector_source import SectorRange, UnreadError
from disc_badger.disc.udf import (
    UdfBlockAddress,
    UdfDirectoryEntry,
    UdfFileEntry,
    UdfFileSystem,
)


@dataclass
class _Directory:
    """A directory's entries, found by name.

    Attributes:
        entries: Its entries, each by its name, case folded, in the directory's
            order.
        partly_parsed: Whether a FID that isn't valid ended the list early. Any
            name may then be among the entries missing.
    """

    entries: dict[str, UdfDirectoryEntry]
    partly_parsed: bool


@dataclass(frozen=True)
class _FileLocation:
    """Where a file named by a path is.

    Attributes:
        address: Where its File Entry is.
        path: Its path from the root directory, with the names as recorded.
    """

    address: UdfBlockAddress
    path: str


class FileSourceUdf(FileSource):
    """The files in a disc's UDF file system.

    Each directory and File Entry is read the first time a path needs it, and
    kept for the next.
    """

    def __init__(self, file_system: UdfFileSystem) -> None:
        """Make a file source of the files in `file_system`.

        Args:
            file_system: The disc's UDF file system.
        """
        self._file_system = file_system
        # Each directory and File Entry read, by where its File Entry is. A file
        # read a range at a time, such as an IFO file, needs its File Entry for
        # each range.
        self._directories: dict[UdfBlockAddress, _Directory] = {}
        self._file_entries: dict[UdfBlockAddress, UdfFileEntry] = {}

    def _read_file_entry_at_address(
        self,
        address: UdfBlockAddress,
    ) -> UdfFileEntry:
        """Return what the File Entry at `address` says about its file.

        Args:
            address: Where the File Entry is.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a root directory's File Entry that isn't a directory's.
        """
        # If the File Entry was read already, use it.
        file_entry = self._file_entries.get(address)
        if file_entry is not None:
            return file_entry

        # Read the File Entry. If it's the root directory's, check it's a
        # directory's: a volume whose root isn't one has no files.
        file_entry = self._file_system.read_file_entry(address)
        if address == self._file_system.root_address:
            file_entry.check_file_type(
                file_type=udf.FileType.DIRECTORY,
                description="the root directory",
            )

        # Keep it for the next read of the same file or path.
        self._file_entries[address] = file_entry
        return file_entry

    def _read_directory(self, location: _FileLocation) -> _Directory | None:
        """Return the directory at `location`.

        Args:
            location: Where the directory's File Entry is, and its path.

        Returns:
            The directory, or None if the file there isn't a directory.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid.
        """
        # If the directory was read already, use it.
        directory = self._directories.get(location.address)
        if directory is not None:
            return directory

        # Read its File Entry, and check it's a directory's.
        file_entry = self._read_file_entry_at_address(location.address)
        if file_entry.file_type != udf.FileType.DIRECTORY:
            return None

        # Read its entries, and keep them for the next path. Their names are
        # unique once case folded, as reading the directory skips any that
        # aren't.
        udf_directory = self._file_system.read_directory(
            directory=file_entry,
            path=location.path,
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

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory without the name the path gives.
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
                    f"whether {location.path!a} holds {path!a} isn't known "
                    "(the directory can't be fully parsed)"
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

    def _read_file_entry_at_path(self, path: str) -> UdfFileEntry:
        """Return the File Entry of the regular file at `path`.

        It finds where the File Entry is from `path`, then reads it as
        `_read_file_entry_at_address` does.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives, or if the file isn't a regular file, such as a symbolic
                link.
        """
        # Find the file, and check it's a regular file. A symbolic link holds
        # the path it leads to, not the file's data.
        file_entry = self._read_file_entry_at_address(self._find(path).address)
        if file_entry.file_type == udf.FileType.DIRECTORY:
            raise IsADirectoryError(f"{path!a} is a directory")
        file_entry.check_file_type(
            file_type=udf.FileType.FILE,
            description=f"the file {path!a}",
        )
        return file_entry

    @override
    def list_directory(self, path: str) -> tuple[str, ...]:
        """Return the names in the directory at `path`, in its order.

        A partly parsed directory lists the names found before the FID that
        isn't valid.

        Args:
            path: The directory's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            NotADirectoryError: If the file at `path` isn't a directory.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives.
        """
        directory = self._read_directory(self._find(path))
        if directory is None:
            raise NotADirectoryError(f"{path!a} isn't a directory")
        return tuple(entry.name for entry in directory.entries.values())

    @override
    def is_directory(self, path: str) -> bool:
        """Return whether there's a directory at `path`.

        Nothing at `path`, or a file there that isn't a directory, gives False.

        Args:
            path: The path to check. It may not hold the names `.` or `..`.

        Raises:
            UnreadError: If a sector it needs wasn't read, as that may hide a
                directory.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives, as that may hide a directory.
        """
        # Find the file, and check whether its File Entry is a directory's. A
        # directory read already needs no check.
        try:
            location = self._find(path)
        except FileNotFoundError:
            return False
        if location.address in self._directories:
            return True
        file_entry = self._read_file_entry_at_address(location.address)
        return file_entry.file_type == udf.FileType.DIRECTORY

    @override
    def is_file(self, path: str) -> bool:
        """Return whether there's a regular file at `path`.

        Nothing at `path`, or a directory or another kind of file there, such as
        a symbolic link, gives False.

        Args:
            path: The path to check. It may not hold the names `.` or `..`.

        Raises:
            UnreadError: If a sector it needs wasn't read, as that may hide a
                file.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives, as that may hide a file.
        """
        # Find the file, and check whether its File Entry is a regular file's. A
        # directory read already needs no check.
        try:
            location = self._find(path)
        except FileNotFoundError:
            return False
        if location.address in self._directories:
            return False
        file_entry = self._read_file_entry_at_address(location.address)
        return file_entry.file_type == udf.FileType.FILE

    @override
    def prefetch_files(self, paths: Sequence[str]) -> None:
        """Read the File Entry of each file at `paths`, and keep it.

        The directories on the way are read and kept too. A file that can't be
        found, or whose File Entry can't be read, is skipped, left for the
        operation reading it to report.

        Args:
            paths: The files' paths. None may hold the names `.` or `..`.
        """
        for path in paths:
            with suppress(FileNotFoundError, UnreadError, DiscFormatError):
                # The File Entry is kept as it's read, which is all that's
                # wanted, so the one returned isn't needed.
                _ = self._read_file_entry_at_address(self._find(path).address)

    @override
    def read_file_size_bytes(self, path: str) -> int:
        """Return how many bytes the file at `path` holds, without reading them.

        It also gives the size of a file too large for `read_file`.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives, or if the file isn't a regular file, such as a symbolic
                link.
        """
        return self._read_file_entry_at_path(path).size_bytes

    @override
    def read_file(self, path: str) -> bytes:
        """Return the whole of the file at `path`.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives; if the file isn't a regular file, such as a symbolic
                link; or if it holds more than `READ_MAX_SIZE_BYTES`.
        """
        # Find the file, and check it's a regular file, not too large to read
        # whole.
        file_entry = self._read_file_entry_at_path(path)
        if file_entry.size_bytes > file_source.READ_MAX_SIZE_BYTES:
            message = (
                f"{path!a} is {file_entry.size_bytes} bytes "
                f"(at most {file_source.READ_MAX_SIZE_BYTES} bytes allowed)"
            )
            raise DiscFormatError(message)

        return self._file_system.read_file_range(
            file_entry=file_entry,
            offset=0,
            size_bytes=file_entry.size_bytes,
        )

    @override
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
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives, or if the file isn't a regular file, such as a symbolic
                link.
            ValueError: If the range isn't all in the file, or holds more than
                `READ_MAX_SIZE_BYTES`, a caller's bug.
        """
        # Check the range isn't too large to read at once, before finding the
        # file: a larger one is a caller's bug, whatever the file.
        if size_bytes > file_source.READ_MAX_SIZE_BYTES:
            message = (
                f"the range of {path!a} is {size_bytes} bytes "
                f"(at most {file_source.READ_MAX_SIZE_BYTES} bytes allowed)"
            )
            raise ValueError(message)

        return self._file_system.read_file_range(
            file_entry=self._read_file_entry_at_path(path),
            offset=offset,
            size_bytes=size_bytes,
        )

    @override
    def read_file_sectors(self, path: str) -> tuple[SectorRange, ...]:
        """Return the runs of the disc's sectors holding the file at `path`.

        The runs are in the file's order, each holding the sectors its part of
        the data needs; the data itself isn't read. Data the disc doesn't
        record, which reads as zeros, and data embedded in the File Entry have
        no sectors of their own, so are left out. A run starting where the one
        before it ends is merged into it.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid, including
                a partly parsed directory on the way without the name `path`
                gives; if the file isn't a regular file, such as a symbolic
                link; or if an extent before the file's last doesn't fill its
                last block, or the file has data in a block outside its
                partition.
            DiscUnsupportedError: If the file has data in a metadata partition.
        """
        return self._read_file_entry_at_path(path).find_sectors(
            description=f"the file {path!a}",
        )
