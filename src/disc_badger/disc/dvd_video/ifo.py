# SPDX-License-Identifier: GPL-3.0-or-later
"""`IfoFile`: an IFO file read from either of its copies, a sector at a time."""

# An IFO file's primary and backup copies hold the same bytes, so a sector one
# copy can't give may be read from the other, if they're the same size: a disc
# missing a different sector from each can still be read whole. The tables in an
# IFO point to each other by offset, and a reader needs only some of them, so a
# sector is read only when a range holding it is asked for, except both copies'
# first sectors, which are read when the IFO is opened to check them, as both
# copies' sizes are. None of the backup copy's other sectors is read while the
# primary copy gives every sector, and every table read from it is valid.
#
# A table the primary copy gives but that isn't valid is read again, each sector
# from the backup copy first, as libdvdread reads the backup copy when the
# primary copy's tables can't be used (`ifoOpen` in `src/ifo_read.c`).
# libdvdread then reads every table from the backup copy; only the table that
# isn't valid is read again here, so a table the primary copy gives correctly is
# never taken from the backup copy. Each copy keeps the sectors read from it, so
# no sector of either copy is read twice, whichever copy is read first.
#
# Each sector of a copy is one sector on the disc: UDF records a file's data in
# extents starting at a block, each block a sector, and all but the last extent
# a whole number of blocks (ECMA-167 part 4 section 12.1, figure 8). On a disc
# that breaks that, a sector of a copy may span two on the disc, so one the disc
# can't give fails two of the copy's, each then read from the other copy:
# slower, but the bytes are still right.
#
# Both copies start with a signature saying which kind of IFO it is, from
# libdvdread's `src/dvdread/ifo_types.h`::
#
#     bytes 0-11  vmg_identifier: "DVDVIDEO-VMG", in the Video Manager's IFO,
#                 `VIDEO_TS`; or vts_identifier: "DVDVIDEO-VTS", in a title
#                 set's IFO. Both as ASCII.

import logging
import re
from collections.abc import Callable

# Import the file source package by its full name: `file_source` names a
# parameter and a field here.
import disc_badger.disc.file_source
from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.file_source import FileSource
from disc_badger.disc.sector_source import SECTOR_SIZE_BYTES, UnreadError

_LOGGER = logging.getLogger(__name__)

VIDEO_TS_PATH = "VIDEO_TS"
"""The path of the directory holding the DVD-Video files."""

VMG_NAME = "VIDEO_TS"
"""The name of the Video Manager's IFO, without its directory or extension."""

# The Video Manager's IFO's signature.
_VMG_SIGNATURE = b"DVDVIDEO-VMG"

# A title set's IFO, numbered from 01 to 99, and its signature.
_VTS_NAME_PATTERN = re.compile(r"VTS_(0[1-9]|[1-9][0-9])_0")
_VTS_SIGNATURE = b"DVDVIDEO-VTS"


def _find_signature(name: str) -> bytes:
    """Return the signature the IFO file `name` starts with.

    Args:
        name: The IFO's name, without its directory or extension.

    Raises:
        ValueError: If no IFO is named `name`.
    """
    if name == VMG_NAME:
        return _VMG_SIGNATURE
    if _VTS_NAME_PATTERN.fullmatch(name) is None:
        message = (
            f"no IFO is named {name!a} ('VIDEO_TS' or 'VTS_01_0' to 'VTS_99_0'"
            " required)"
        )
        raise ValueError(message)
    return _VTS_SIGNATURE


def _pick_error(
    errors: list[UnreadError | DiscFormatError],
) -> UnreadError | DiscFormatError:
    """Return the error to raise when no read gave what's needed.

    Args:
        errors: Why each read failed, in the order tried. It mustn't be empty.
    """
    # Prefer a sector that wasn't read: reading the disc again may give it.
    unread_errors = [
        error for error in errors if isinstance(error, UnreadError)
    ]
    return (unread_errors or errors)[0]


class _IfoCopy:
    """One of the two copies of an IFO file, read a sector at a time.

    A sector read is kept, as is why one couldn't be read, so none is asked for
    twice.

    Attributes:
        path: The copy's path.
        size_bytes: How many bytes it holds.
    """

    path: str
    size_bytes: int

    def __init__(
        self,
        file_source: FileSource,
        path: str,
        size_bytes: int,
    ) -> None:
        """Hold the copy at `path` in `file_source`, which is `size_bytes` long.

        Args:
            file_source: The disc's files.
            path: The copy's path.
            size_bytes: How many bytes it holds.
        """
        self._file_source = file_source
        self.path = path
        self.size_bytes = size_bytes

        # Each sector read, and why each that couldn't be read couldn't be, by
        # its index in the copy.
        self._sectors: dict[int, bytes] = {}
        self._sector_errors: dict[int, UnreadError | DiscFormatError] = {}

    def read_sector(self, index: int) -> bytes:
        """Return a sector of the copy: a whole sector, or the copy's end.

        Args:
            index: The sector's index in the copy, from 0. It must be in the
                copy.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If the structures it needs aren't valid.
        """
        # A sector read before, or that couldn't be, isn't asked for again.
        if index in self._sectors:
            return self._sectors[index]
        if index in self._sector_errors:
            raise self._sector_errors[index]

        # Read the sector. The copy's size was read at this path, and a disc's
        # files don't change, so the file is still there: the read can't raise
        # FileNotFoundError or IsADirectoryError. If it can't be read, keep why,
        # and raise.
        offset = index * SECTOR_SIZE_BYTES
        try:
            sector = self._file_source.read_file_range(
                path=self.path,
                offset=offset,
                size_bytes=min(SECTOR_SIZE_BYTES, self.size_bytes - offset),
            )
        except (UnreadError, DiscFormatError) as error:
            self._sector_errors[index] = error
            raise
        self._sectors[index] = sector
        return sector

    def read_first_sector(
        self,
        signature: bytes,
    ) -> bytes | UnreadError | DiscFormatError:
        """Return the copy's first sector, or why it couldn't be read.

        A copy whose first sector couldn't be read can't be chosen, but may
        still be the spare, so the caller sorts the outcome: bytes mean the copy
        may be chosen, and an error is kept to raise if no copy can be.

        Args:
            signature: The bytes an IFO of its kind starts with.

        Raises:
            DiscFormatError: If the first sector reads but doesn't start with
                `signature`.
        """
        # Read the first sector. If it can't be read, return why: that says only
        # that the sector couldn't be had, not that the copy holds another kind
        # of IFO.
        try:
            first_sector = self.read_sector(0)
        except (UnreadError, DiscFormatError) as error:
            return error

        # If it doesn't start with the signature, it isn't a copy of this IFO.
        prefix = first_sector[: len(signature)]
        if prefix != signature:
            message = (
                f"{self.path!a} starts with {prefix!a} ({signature!a} required)"
            )
            raise DiscFormatError(message)
        return first_sector


def _find_copy(
    file_source: FileSource,
    path: str,
) -> _IfoCopy | None:
    """Return the copy of an IFO file at `path`, or None if there's none.

    Nothing at `path`, or a directory there, gives None. Only the copy's size is
    read.

    Args:
        file_source: The disc's files.
        path: The copy's path.

    Raises:
        UnreadError: If its size wasn't read.
        DiscFormatError: If the structures holding its size aren't valid, or
            it's larger than a file read whole may be.
    """
    # Read the copy's size. If there's no file at `path`, there's no copy.
    try:
        size_bytes = file_source.read_file_size_bytes(path)
    except (FileNotFoundError, IsADirectoryError):
        return None

    # Bound the copy's size as a file read whole is bounded: its sectors are
    # kept as they're read, so a whole copy may end up held, and both copies at
    # worst, though each is read a sector at a time. A real IFO typically holds
    # tens of kB.
    limit = disc_badger.disc.file_source.READ_MAX_SIZE_BYTES
    if size_bytes > limit:
        message = (
            f"{path!a} is {size_bytes} bytes (at most {limit} bytes allowed)"
        )
        raise DiscFormatError(message)
    return _IfoCopy(file_source=file_source, path=path, size_bytes=size_bytes)


def _find_spare(
    chosen_copy: _IfoCopy,
    usable_copies: list[_IfoCopy],
) -> _IfoCopy | None:
    """Return the copy that stands in for the chosen copy, if there's one.

    A usable copy that isn't the same size can't stand in, and is logged.

    Args:
        chosen_copy: The chosen copy.
        usable_copies: The copies that may be used, the chosen copy among them.
    """
    # If there's no other usable copy, there's no spare.
    other_copy = next(
        (copy for copy in usable_copies if copy is not chosen_copy),
        None,
    )
    if other_copy is None:
        return None

    # If the other copy's size differs, the two aren't copies of each other, so
    # it can't stand in for the chosen copy, which is then read alone, as
    # libdvdread reads only one copy and never compares them.
    if other_copy.size_bytes != chosen_copy.size_bytes:
        _LOGGER.warning(
            "%s (%d bytes) can't stand in for %s (%d bytes)",
            other_copy.path,
            other_copy.size_bytes,
            chosen_copy.path,
            chosen_copy.size_bytes,
        )
        return None
    return other_copy


def make_ifo_copy_paths(name: str) -> tuple[str, str]:
    """Return the paths of an IFO file's primary and backup copies.

    Args:
        name: The IFO's name, without its directory or extension, such as
            `VTS_01_0`.

    Returns:
        The primary copy's path, then the backup copy's.
    """
    return f"{VIDEO_TS_PATH}/{name}.IFO", f"{VIDEO_TS_PATH}/{name}.BUP"


class IfoFile:
    """An IFO file, read from either of its copies, a sector at a time.

    Each sector is read from the chosen copy: the primary copy, or the backup
    copy if the primary copy can't be used. A sector the chosen copy can't give
    is read from the other copy, the spare, unless opening the IFO ruled it out:
    its size couldn't be read, is too large to read, or differs from the chosen
    copy's, or its first sector read but doesn't start with the signature. A
    table read with `read_table` that the primary copy gives but that isn't
    valid is read again, from the backup copy first.

    Attributes:
        name: The IFO's name, without its directory or extension, such as
            `VTS_01_0`.
        size_bytes: How many bytes it holds.
        used_backup: Whether the backup copy gave any sector used so far.
    """

    name: str
    size_bytes: int
    used_backup: bool

    def __init__(
        self,
        file_source: FileSource,
        name: str,
    ) -> None:
        """Find a copy of the IFO file `name` that starts with its signature.

        Both copies' sizes and first sectors are read. None of the backup copy's
        other sectors is read while the primary copy gives every sector, and
        every table read from it is valid. A copy that can't be used is logged.

        Args:
            file_source: The disc's files.
            name: The IFO's name, without its directory or extension:
                `VIDEO_TS`, or a title set's, such as `VTS_01_0`.

        Raises:
            ValueError: If no IFO is named `name`.
            FileNotFoundError: If neither copy is there.
            UnreadError: If no copy could be chosen, and something needed to
                check one, its size or first sector, wasn't read; the first such
                error is raised.
            DiscFormatError: If no copy could be chosen, and everything needed
                to check them was read: each is too large to read, doesn't start
                with the signature, or its structures aren't valid; the first
                such error is raised.
        """
        # Find the name's signature first, so a name no IFO has raises
        # ValueError, a caller's bug, before any work.
        signature = _find_signature(name)

        self._file_source = file_source
        self.name = name
        self._primary_path, self._backup_path = make_ifo_copy_paths(name)

        # While a table is read again from the backup copy, the backup copy, or
        # None.
        self._backup_first_copy: _IfoCopy | None = None

        # The sectors a copy couldn't give that the other gave, by the path of
        # the copy that couldn't and the sector's index, so each is logged once.
        self._logged_stand_ins: set[tuple[str, int]] = set()

        self._chosen_copy, self._spare_copy = self._find_copies(signature)
        self.size_bytes = self._chosen_copy.size_bytes
        self.used_backup = self._chosen_copy.path == self._backup_path

    def _find_copies(
        self,
        signature: bytes,
    ) -> tuple[_IfoCopy, _IfoCopy | None]:
        """Return the chosen copy, and the spare if there's one.

        The primary copy is chosen if it can be used, and the backup copy if
        not. The spare is the other copy, if it's the same size, and starts with
        the signature or its first sector couldn't be read, which doesn't rule
        out its other sectors. A copy that can't be used is logged, as is a
        missing one, and a usable copy that can't stand in because its size
        differs.

        Args:
            signature: The bytes an IFO of its kind starts with.

        Raises:
            FileNotFoundError: If neither copy is there.
            UnreadError: If no copy could be chosen, and something needed to
                check one, its size or first sector, wasn't read; the first such
                error is raised.
            DiscFormatError: If no copy could be chosen, and everything needed
                to check them was read: each is too large to read, doesn't start
                with the signature, or its structures aren't valid; the first
                such error is raised.
        """
        paths = (self._primary_path, self._backup_path)

        # Why each copy can't be chosen, by its path. The backup copy is found
        # before the primary copy's first sector is read, so the errors don't
        # come in the copies' order.
        errors: dict[str, UnreadError | DiscFormatError] = {}

        # Find both copies, the backup copy too, so whether it can be the spare
        # doesn't depend on which sectors the drive gave this time.
        copies: dict[str, _IfoCopy] = {}
        for path in paths:
            # If the copy can't be found, keep why, and go on without it.
            try:
                copy = _find_copy(file_source=self._file_source, path=path)
            except (UnreadError, DiscFormatError) as error:
                _LOGGER.warning("%s can't be used (%s)", path, error)
                errors[path] = error
                continue

            # If the copy isn't there, go on without it: the other may stand in
            # for it.
            if copy is None:
                _LOGGER.debug("no file %s", path)
                continue
            copies[path] = copy

        # If neither copy is there, raise FileNotFoundError.
        if not copies and not errors:
            message = f"no file {self._primary_path!a} or {self._backup_path!a}"
            raise FileNotFoundError(message)

        # Check both copies, so which can be relied on is known from the start.
        usable_copies: list[_IfoCopy] = []
        first_sectors: dict[str, bytes] = {}
        for copy in copies.values():
            # Check the copy's signature. If it can't be used, keep why, and go
            # on without it.
            try:
                first_sector = copy.read_first_sector(signature)
            except DiscFormatError as error:
                _LOGGER.warning("%s can't be used (%s)", copy.path, error)
                errors[copy.path] = error
                continue

            # The copy may be used. If its first sector couldn't be read, keep
            # why: the copy can't be chosen, but may still give other sectors as
            # the spare.
            usable_copies.append(copy)
            if not isinstance(first_sector, bytes):
                _LOGGER.warning(
                    "%s can't be checked (%s)",
                    copy.path,
                    first_sector,
                )
                errors[copy.path] = first_sector
                continue
            first_sectors[copy.path] = first_sector

        # Choose the first copy whose first sector was read, the primary copy
        # first. If none was, raise the error a read gave, an unread sector
        # first, and the primary copy's before the backup copy's.
        chosen_copy = next(
            (copy for copy in usable_copies if copy.path in first_sectors),
            None,
        )
        if chosen_copy is None:
            raise _pick_error(
                [errors[path] for path in paths if path in errors]
            )

        # Find the spare.
        spare_copy = _find_spare(
            chosen_copy=chosen_copy,
            usable_copies=usable_copies,
        )
        return chosen_copy, spare_copy

    def _read_sector(self, index: int) -> bytes:
        """Return a sector of the IFO, from either copy.

        Args:
            index: The sector's index in the IFO, from 0. It must be in the IFO.

        Raises:
            UnreadError: If the sector wasn't read from either copy, or from the
                chosen copy if there's no spare.
            DiscFormatError: If neither copy's structures give the sector, or
                the chosen copy's don't if there's no spare.
        """
        # Read from the chosen copy first, or from the backup copy first while a
        # table is read again from it.
        first_copy, second_copy = self._chosen_copy, self._spare_copy
        if self._backup_first_copy is not None:
            first_copy, second_copy = self._backup_first_copy, self._chosen_copy

        # Read the sector from the first copy. If it reads, note whether the
        # backup copy gave it, and use it.
        try:
            sector = first_copy.read_sector(index)
        except (UnreadError, DiscFormatError) as error:
            first_error = error
        else:
            self.used_backup = (
                self.used_backup or first_copy.path == self._backup_path
            )
            return sector

        # If there's no second copy, raise.
        if second_copy is None:
            raise first_error

        # Read it from the second copy. If it can't give it either, raise, an
        # unread sector first.
        try:
            sector = second_copy.read_sector(index)
        except (UnreadError, DiscFormatError) as second_error:
            raise _pick_error([first_error, second_error]) from None

        # The second copy gave it: log it the first time, note whether the
        # backup copy gave it, and use it.
        if (first_copy.path, index) not in self._logged_stand_ins:
            _LOGGER.debug(
                "sector %d of %s read from %s (%s)",
                index,
                first_copy.path,
                second_copy.path,
                first_error,
            )
            self._logged_stand_ins.add((first_copy.path, index))
        self.used_backup = (
            self.used_backup or second_copy.path == self._backup_path
        )
        return sector

    def _read_table[T](self, read: Callable[[], T]) -> T:
        """Return what `read` reads from the IFO, or the backup copy's table.

        Args:
            read: Reads a table, as `read_table` takes it.

        Returns:
            What `read` returns.

        Raises:
            UnreadError: As `read_table` raises it.
            DiscFormatError: As `read_table` raises it.
        """
        # Read the table. If it's valid, use it.
        try:
            table = read()
        except DiscFormatError as error:
            primary_error = error
        else:
            return table

        # If the backup copy is chosen, or can't stand in for the primary copy,
        # there's no other copy to read the table from, so raise.
        backup_copy = self._spare_copy
        if backup_copy is None or backup_copy.path != self._backup_path:
            raise primary_error

        # Read the table again, each sector from the backup copy first. If it
        # isn't valid either, raise, an unread sector first, as reading the disc
        # again may give it, and the primary copy's error before the backup
        # copy's.
        self._backup_first_copy = backup_copy
        try:
            table = read()
        except (UnreadError, DiscFormatError) as backup_error:
            _LOGGER.debug(
                "a table in %s can't be read from %s either (%s)",
                self._chosen_copy.path,
                backup_copy.path,
                backup_error,
            )
            raise _pick_error([primary_error, backup_error]) from None
        finally:
            self._backup_first_copy = None

        # The backup copy's table is valid: use it, and say so.
        _LOGGER.warning(
            "a table in %s is read from %s instead (%s)",
            self._chosen_copy.path,
            backup_copy.path,
            primary_error,
        )
        return table

    def read_range(
        self,
        offset: int,
        size_bytes: int,
    ) -> bytes:
        """Return `size_bytes` of the IFO, from `offset` bytes in.

        Only the sectors holding the range are read.

        Args:
            offset: Where the range starts, in bytes from the start of the IFO:
                0 or more.
            size_bytes: How many bytes to read: 0 or more.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy.
            DiscFormatError: If the range runs past the IFO's end, or the
                structures it needs aren't valid.
            ValueError: If `offset` or `size_bytes` is negative, a caller's bug.
        """
        # Check the range's offset and size: a negative one is a caller's bug,
        # as the disc's fields are never negative.
        if offset < 0:
            message = f"the range's offset is {offset} (0 or more required)"
            raise ValueError(message)
        if size_bytes < 0:
            message = (
                f"the range's size is {size_bytes} bytes (0 or more required)"
            )
            raise ValueError(message)

        # Check the range is in the IFO. Only the disc can put it past the end,
        # as every range read is where the disc's structures say: the IFO may be
        # short, or a structure may give the wrong offset or size.
        end = offset + size_bytes
        if end > self.size_bytes:
            message = (
                f"the range of {size_bytes} bytes at {offset} isn't all in "
                f"{self._chosen_copy.path!a} (it's {self.size_bytes} bytes)"
            )
            raise DiscFormatError(message)

        # An empty range needs no sector.
        if size_bytes == 0:
            return b""

        # Read the sectors holding the range, and take the range from them.
        first_index = offset // SECTOR_SIZE_BYTES
        last_index = (end - 1) // SECTOR_SIZE_BYTES
        sectors = b"".join(
            self._read_sector(index)
            for index in range(first_index, last_index + 1)
        )
        start = offset - first_index * SECTOR_SIZE_BYTES
        return sectors[start : start + size_bytes]

    def read_table[T](self, read: Callable[[], T]) -> T:
        """Return what `read` reads from the IFO, or the backup copy's table.

        If `read` raises `DiscFormatError`, it's called again, with each sector
        read from the backup copy first, then the primary copy, if the primary
        copy is chosen and the backup copy is its spare. If the backup copy's
        table is valid, it's used, and that's logged.

        Args:
            read: Reads a table from this IFO with `read_range`. It mustn't call
                `read_table`.

        Returns:
            What `read` returns.

        Raises:
            UnreadError: If a sector it needs wasn't read from either copy, or
                the backup copy's table needs a sector neither copy gives.
            DiscFormatError: If the chosen copy's table isn't valid, and the
                backup copy's can't be read instead, or isn't valid either; the
                chosen copy's error is raised.
        """
        # Read the table. If it can't be read, none of the sectors read for it
        # is used, so the backup copy counts as used only if it was before.
        used_backup = self.used_backup
        try:
            return self._read_table(read)
        except (UnreadError, DiscFormatError):
            self.used_backup = used_backup
            raise
