# SPDX-License-Identifier: GPL-3.0-or-later
"""A stand-in for a file source: `FileSourceFake`."""

import math
from collections.abc import Mapping, Sequence
from typing import override

from disc_badger.disc import (
    SECTOR_SIZE_BYTES,
    DiscFormatError,
    DiscUnsupportedError,
    UnreadError,
    file_source,
)
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.paths import split_path
from disc_badger.disc.sector_source import SectorRange


def _fold_path(path: str) -> tuple[str, ...]:
    """Return the names in `path`, case folded.

    Args:
        path: A path from the root directory. It may not hold the names `.` or
            `..`.
    """
    return tuple(name.casefold() for name in split_path(path))


class FileSourceFake(FileSource):
    """Synthetic files in memory, in directories their paths make.

    Attributes:
        calls: Each call made that reads or prefetches a file, as the method's
            name and the path, in the order made: one for each path a prefetch
            is given.
    """

    calls: list[tuple[str, str]]

    def __init__(
        self,
        files: Mapping[str, bytes],
        errors: Mapping[str, UnreadError | DiscFormatError] | None = None,
        sector_errors: (
            Mapping[tuple[str, int], UnreadError | DiscFormatError] | None
        ) = None,
        file_sectors: Mapping[str, tuple[SectorRange, ...]] | None = None,
        file_sectors_errors: (
            Mapping[str, DiscFormatError | DiscUnsupportedError] | None
        ) = None,
    ) -> None:
        """Hold `files`, each file's data by its path.

        Each directory lists its names in the order `files` first gives them.

        Args:
            files: Each file's data, by its path. A path may not be inside
                another file, be a directory, hold the names `.` or `..`, or
                give a name another path gives in another case, as
                `FileSourceUdf` would find only one of the two.
            errors: The error each operation on a path raises, by the path, or
                None for none. It's raised for any path at or under the path
                given, as if the File Entry recorded there couldn't be used, so
                the path must be a file's or a directory's in `files`.
            sector_errors: The error a read of a sector of a file's data raises,
                by the file's path and the sector's index in it, from 0, or None
                for none. It's raised by any read including the sector, as if
                that sector couldn't be read, so the path must be a file's in
                `files`.
            file_sectors: The runs of the disc's sectors `read_file_sectors`
                gives for a file, by its path, or None for none. The path must
                be a file's in `files`. A file not given has one run, or none if
                it's empty: the files are laid out back to back from sector 0,
                in the order `files` gives them, as a pressed DVD lays out a
                title set's VOB files.
            file_sectors_errors: The error `read_file_sectors` raises for a
                file, by its path, or None for none, as if the disc recorded
                where its data is in a way that can't be used. The path must be
                a file's in `files`.
        """
        self.calls = []

        # Each file's data, and each directory's names, by its path's names,
        # case folded. The root directory's path has no names.
        self._files: dict[tuple[str, ...], bytes] = {}
        self._directories: dict[tuple[str, ...], list[str]] = {(): []}
        for path, data in files.items():
            # List each name in its directory the first time it's given, making
            # the directories on the way.
            names = split_path(path)
            folded = _fold_path(path)
            for depth, name in enumerate(names):
                parent = folded[:depth]
                child = folded[: depth + 1]
                assert parent not in self._files, f"{path!a} is inside a file"
                if child in self._files or child in self._directories:
                    assert name in self._directories[parent], (
                        f"{path!a} gives {name!a} in another case"
                    )
                    continue
                self._directories[parent].append(name)
                if depth < len(names) - 1:
                    self._directories[child] = []

            # Check the path isn't a directory's, and keep the file's data.
            assert folded not in self._directories, f"{path!a} is a directory"
            self._files[folded] = data

        # Keep the error for each path, by its names, case folded, checking
        # there's a file or directory there for it to stand for.
        self._errors: dict[tuple[str, ...], UnreadError | DiscFormatError] = {}
        for path, error in (errors or {}).items():
            folded = _fold_path(path)
            assert folded in self._files or folded in self._directories, (
                f"no file or directory {path!a} for its error"
            )
            self._errors[folded] = error

        # Keep the error for each sector of a file's data, by the file's names,
        # case folded, and the sector's index, checking the file is there.
        self._sector_errors: dict[
            tuple[tuple[str, ...], int],
            UnreadError | DiscFormatError,
        ] = {}
        for (path, index), error in (sector_errors or {}).items():
            folded = _fold_path(path)
            assert folded in self._files, f"no file {path!a} for its sector"
            self._sector_errors[folded, index] = error

        # Lay out each file's data in one run, back to back from sector 0, then
        # keep the runs given for a file in place of its own.
        self._file_sectors: dict[tuple[str, ...], tuple[SectorRange, ...]] = {}
        first_lba = 0
        for folded, data in self._files.items():
            sector_count = math.ceil(len(data) / SECTOR_SIZE_BYTES)
            self._file_sectors[folded] = (
                (SectorRange(first_lba=first_lba, sector_count=sector_count),)
                if sector_count
                else ()
            )
            first_lba += sector_count
        for path, sector_ranges in (file_sectors or {}).items():
            folded = _fold_path(path)
            assert folded in self._files, f"no file {path!a} for its sectors"
            self._file_sectors[folded] = sector_ranges

        # Keep the error finding each file's sectors raises, by its names, case
        # folded, checking the file is there.
        self._file_sectors_errors: dict[
            tuple[str, ...],
            DiscFormatError | DiscUnsupportedError,
        ] = {}
        for path, error in (file_sectors_errors or {}).items():
            folded = _fold_path(path)
            assert folded in self._files, (
                f"no file {path!a} for its sectors' error"
            )
            self._file_sectors_errors[folded] = error

    def _raise_error(self, path: str) -> None:
        """Raise the error given for `path`, or for a path it's under, if any.

        Args:
            path: The path an operation was given.

        Raises:
            UnreadError: If that's the error given.
            DiscFormatError: If that's the error given.
        """
        folded = _fold_path(path)
        for depth in range(len(folded) + 1):
            error = self._errors.get(folded[:depth])
            if error is not None:
                raise error

    def _raise_sector_error(
        self,
        path: str,
        offset: int,
        size_bytes: int,
    ) -> None:
        """Raise the error given for a sector holding part of a range, if any.

        Args:
            path: The file's path.
            offset: Where the range starts, in bytes from the start of the file.
            size_bytes: How many bytes it holds.

        Raises:
            UnreadError: If that's the error given for the first such sector.
            DiscFormatError: If that's the error given likewise.
        """
        # An empty range holds no sector, as `UdfFileSystem.read_file_range`
        # reads none for it.
        if size_bytes == 0:
            return

        folded = _fold_path(path)
        first_index = offset // SECTOR_SIZE_BYTES
        last_index = (offset + size_bytes - 1) // SECTOR_SIZE_BYTES
        for index in range(first_index, last_index + 1):
            error = self._sector_errors.get((folded, index))
            if error is not None:
                raise error

    def _find_file(self, path: str) -> tuple[str, ...]:
        """Return the names in the path of the file at `path`, case folded.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            UnreadError: If that's the error given for `path`, or a path it's
                under.
            DiscFormatError: If that's the error given likewise.
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
        """
        self._raise_error(path)
        folded = _fold_path(path)
        if folded in self._directories:
            raise IsADirectoryError(f"{path!a} is a directory")
        if folded not in self._files:
            raise FileNotFoundError(f"no file or directory {path!a}")
        return folded

    def _find_file_data(self, path: str) -> bytes:
        """Return the data of the file at `path`.

        Args:
            path: The file's path. It may not hold the names `.` or `..`.

        Raises:
            UnreadError: If that's the error given for `path`, or a path it's
                under.
            DiscFormatError: If that's the error given likewise.
            FileNotFoundError: If nothing is at `path`.
            IsADirectoryError: If there's a directory at `path`.
        """
        return self._files[self._find_file(path)]

    @override
    def list_directory(self, path: str) -> tuple[str, ...]:
        self._raise_error(path)
        folded = _fold_path(path)
        if folded in self._files:
            raise NotADirectoryError(f"{path!a} isn't a directory")
        if folded not in self._directories:
            raise FileNotFoundError(f"no file or directory {path!a}")
        return tuple(self._directories[folded])

    @override
    def is_directory(self, path: str) -> bool:
        self._raise_error(path)
        return _fold_path(path) in self._directories

    @override
    def is_file(self, path: str) -> bool:
        self._raise_error(path)
        return _fold_path(path) in self._files

    @override
    def prefetch_files(self, paths: Sequence[str]) -> None:
        # Check each path as `FileSourceUdf` does, refusing dot names. There's
        # nothing to read ahead.
        for path in paths:
            _ = _fold_path(path)
            self.calls.append(("prefetch_files", path))

    @override
    def read_file_size_bytes(self, path: str) -> int:
        self.calls.append(("read_file_size_bytes", path))
        return len(self._find_file_data(path))

    @override
    def read_file(self, path: str) -> bytes:
        self.calls.append(("read_file", path))
        data = self._find_file_data(path)

        # Restate `FileSourceUdf.read_file`'s size check and message on purpose,
        # so the shared tests hold for both: they catch the two drifting apart.
        if len(data) > file_source.READ_MAX_SIZE_BYTES:
            message = (
                f"{path!a} is {len(data)} bytes "
                f"(at most {file_source.READ_MAX_SIZE_BYTES} bytes allowed)"
            )
            raise DiscFormatError(message)

        self._raise_sector_error(path=path, offset=0, size_bytes=len(data))
        return data

    @override
    def read_file_range(
        self,
        path: str,
        offset: int,
        size_bytes: int,
    ) -> bytes:
        self.calls.append(("read_file_range", path))

        # Restate the range checks of `FileSourceUdf.read_file_range` and
        # `UdfFileSystem.read_file_range`, with their messages, on purpose, so
        # the shared tests hold for both: they catch the two drifting apart.
        if size_bytes > file_source.READ_MAX_SIZE_BYTES:
            message = (
                f"the range of {path!a} is {size_bytes} bytes "
                f"(at most {file_source.READ_MAX_SIZE_BYTES} bytes allowed)"
            )
            raise ValueError(message)

        data = self._find_file_data(path)
        end = offset + size_bytes
        if offset < 0 or size_bytes < 0 or end > len(data):
            message = (
                f"the range of {size_bytes} bytes at {offset} isn't all in the "
                f"file (it's {len(data)} bytes)"
            )
            raise ValueError(message)

        self._raise_sector_error(
            path=path,
            offset=offset,
            size_bytes=size_bytes,
        )
        return data[offset:end]

    @override
    def read_file_sectors(self, path: str) -> tuple[SectorRange, ...]:
        self.calls.append(("read_file_sectors", path))
        folded = self._find_file(path)
        error = self._file_sectors_errors.get(folded)
        if error is not None:
            raise error
        return self._file_sectors[folded]
