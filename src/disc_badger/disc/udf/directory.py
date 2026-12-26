# SPDX-License-Identifier: GPL-3.0-or-later
"""Directories: the files each lists, by name."""

import logging
import math
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.paths import NAMES_RESERVED
from disc_badger.disc.udf.allocation_descriptor import parse_long_ad
from disc_badger.disc.udf.basic_types import (
    decode_compressed_unicode,
    parse_uint,
)
from disc_badger.disc.udf.descriptor_tag import (
    TagIdentifier,
    log_bad_crc,
    parse_tag,
)
from disc_badger.disc.udf.partition import UdfBlockAddress, UdfPartition

_LOGGER = logging.getLogger(__name__)

# A FID, from ECMA-167 part 4 section 14.4, figure 12, with its File
# Characteristics from section 14.4.3, figure 13::
#
#     bytes 0-15   Descriptor Tag
#     bytes 16-17  File Version Number
#     byte 18      File Characteristics
#                  bits 7-5: reserved
#                  bit 4: Metadata (in a stream directory: the stream holds
#                         implementation use data, not the user's)
#                  bit 3: Parent (the entry is the parent directory's)
#                  bit 2: Deleted
#                  bit 1: Directory
#                  bit 0: Existence (1: the file needn't be shown to the user)
#     byte 19      Length of File Identifier (L_FI)
#     bytes 20-35  ICB (a long_ad: where the file's File Entry is)
#     bytes 36-37  Length of Implementation Use (L_IU)
#     bytes 38-    Implementation Use (L_IU bytes), then File Identifier (L_FI
#                  bytes: the file's name, in OSTA Compressed Unicode), then
#                  Padding to a multiple of 4 bytes
#
# A directory's data holds them back to back, each as long as its own lengths
# make it, so one is found only by stepping over those before it.
_FID_CHARACTERISTICS_BYTE = 18
_FID_IDENTIFIER_LENGTH_BYTE = 19
_FID_ICB_BYTES = slice(20, 36)
_FID_IMPLEMENTATION_USE_LENGTH_BYTES = slice(36, 38)
FID_FIXED_SIZE_BYTES = 38
_FID_ALIGNMENT_SIZE_BYTES = 4
_CHARACTERISTIC_DELETED = 0x04
_CHARACTERISTIC_PARENT = 0x08
_CHARACTERISTIC_METADATA = 0x10

# The entries that give no file to list: a deleted file, the parent directory,
# and a stream's implementation use data.
_CHARACTERISTICS_NOT_LISTED = (
    _CHARACTERISTIC_DELETED | _CHARACTERISTIC_PARENT | _CHARACTERISTIC_METADATA
)

# Characters a name can't hold, as each would change what a path means: the
# separators of paths, and NUL, which ends a string in C.
_NAME_FORBIDDEN_CHARACTERS = ("/", "\\", "\0")

# Bound a directory's data and the FIDs read from it, as the disc is untrusted
# input. A real disc's directories typically list tens of files, in a few kB.
# The standards allow far more: a Blu-ray's directory may list 100,000 clips,
# numbered 00000 to 99999, each in a FID of 52 bytes or more, at least 5 MiB in
# all. These limits allow that with room to spare, and refuse a directory far
# beyond any real disc's, which would take too long to read and too much memory
# to hold. The FIDs skipped count too, as each is logged.
DIRECTORY_MAX_SIZE_BYTES = 16 * 2**20  # 16 MiB
_DIRECTORY_MAX_FIDS = 128 * 2**10  # 131,072


@dataclass(frozen=True)
class FidFields:
    """What a FID records: one entry of a directory.

    Attributes:
        bad_crc: Whether the descriptor's CRC is wrong.
        characteristics: Its File Characteristics.
        icb: Its ICB: a long_ad, giving where the file's File Entry is.
        file_identifier: Its File Identifier: the file's name, in OSTA
            Compressed Unicode.
        size_bytes: How many bytes the FID takes, its padding included. The next
            FID starts that many bytes after this one's start.
    """

    bad_crc: bool
    characteristics: int
    icb: bytes
    file_identifier: bytes
    size_bytes: int


@dataclass(frozen=True)
class FidListInvalid:
    """A FID that isn't valid, which ends a list: the rest can't be found.

    Attributes:
        reason: Why it isn't valid.
    """

    reason: str


@dataclass(frozen=True)
class FidListTooLong:
    """The limit on FIDs, which ends a list: the FIDs after it are ignored."""


@dataclass(frozen=True)
class FidList:
    """The FIDs in a directory's data, in order, and what ended the list.

    Attributes:
        fids: The FIDs, back to back from where the list starts in the data.
        end: What ended the list early, or None if it runs to the end of the
            data. Fewer bytes than a FID needs at the end of the data are
            ignored, as padding. The list ends early for one of two reasons,
            each logged when the directory is parsed from the list:

            - `FidListInvalid`: a FID isn't valid, so the files recorded after
              it are missing, and the directory is marked partly parsed.
            - `FidListTooLong`: the directory holds more FIDs than the limit,
              and the rest are ignored. The directory isn't marked.
    """

    fids: tuple[FidFields, ...]
    end: FidListInvalid | FidListTooLong | None


@dataclass(frozen=True)
class UdfDirectoryEntry:
    """One file a directory lists: its name, and where its File Entry is.

    Attributes:
        name: The file's name, as the disc records it.
        address: Where the file's File Entry is.
    """

    name: str
    address: UdfBlockAddress


@dataclass(frozen=True)
class UdfDirectory:
    """The files a directory lists.

    Attributes:
        entries: Its entries, in the order the directory records them. No two
            have the same name, ignoring case.
        partly_parsed: Whether a FID that isn't valid ended the list early. The
            files recorded after it are missing. A list the limit on FIDs ends
            early isn't marked: the limit is logged instead.
    """

    entries: tuple[UdfDirectoryEntry, ...]
    partly_parsed: bool


def _log_skipped_fid(
    path: str,
    fid_number: int,
    reason: str,
) -> None:
    """Log that a directory's FID gives no entry, and why.

    Args:
        path: The directory's path.
        fid_number: Which FID it is, counting the directory's FIDs from 1.
        reason: Why it gives no entry.
    """
    _LOGGER.warning(
        "FID %d of UDF directory %a skipped (%s)",
        fid_number,
        path,
        reason,
    )


def _parse_identifier_offset(fixed_fields: bytes) -> int:
    """Return how many bytes into a FID its File Identifier starts.

    Args:
        fixed_fields: The FID's first `FID_FIXED_SIZE_BYTES`.
    """
    # The File Identifier follows the Implementation Use.
    return FID_FIXED_SIZE_BYTES + parse_uint(
        fixed_fields[_FID_IMPLEMENTATION_USE_LENGTH_BYTES],
    )


def parse_fid_size(fixed_fields: bytes) -> int:
    """Return how many bytes a FID takes, its padding included.

    Args:
        fixed_fields: The FID's first `FID_FIXED_SIZE_BYTES`, which give its
            size.
    """
    # The FID ends after its File Identifier, and the padding that takes it to a
    # multiple of 4 bytes.
    unpadded_size_bytes = (
        _parse_identifier_offset(fixed_fields)
        + fixed_fields[_FID_IDENTIFIER_LENGTH_BYTE]
    )
    return (
        math.ceil(unpadded_size_bytes / _FID_ALIGNMENT_SIZE_BYTES)
        * _FID_ALIGNMENT_SIZE_BYTES
    )


def parse_fid(
    directory_data: bytes,
    offset: int,
) -> FidFields:
    """Return the FID at `offset` in a directory's data.

    Args:
        directory_data: The directory's data.
        offset: Where the FID starts in the data, in bytes. The FID's fixed
            fields must all be in the data.

    Raises:
        DiscFormatError: If the FID runs past the data, or there's no valid FID
            there.
    """
    # Find the File Identifier, after the Implementation Use, and the end of the
    # FID. Check the data holds the whole FID, padding included, as its CRC
    # covers that (UDF 2.60 section 2.2.1.2).
    descriptor_name = TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR.name
    fixed_fields = directory_data[offset : offset + FID_FIXED_SIZE_BYTES]
    identifier_start = offset + _parse_identifier_offset(fixed_fields)
    identifier_end = (
        identifier_start + fixed_fields[_FID_IDENTIFIER_LENGTH_BYTE]
    )
    size_bytes = parse_fid_size(fixed_fields)
    if offset + size_bytes > len(directory_data):
        message = (
            f"the {descriptor_name} at byte {offset} runs past the directory's "
            "data"
        )
        raise DiscFormatError(message)

    # Check the tag, and that its CRC covers only the FID. Its location isn't
    # checked, as a FID sits partway through a directory's data, which may even
    # be in the directory's File Entry.
    tag = parse_tag(
        descriptor_bytes=directory_data[offset : offset + size_bytes],
        tag_location=None,
    )
    if (
        tag is None
        or tag.identifier != TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR
    ):
        raise DiscFormatError(f"no {descriptor_name} at byte {offset}")

    return FidFields(
        bad_crc=tag.bad_crc,
        characteristics=fixed_fields[_FID_CHARACTERISTICS_BYTE],
        icb=fixed_fields[_FID_ICB_BYTES],
        file_identifier=directory_data[identifier_start:identifier_end],
        size_bytes=size_bytes,
    )


def parse_fid_list(
    directory_data: bytes,
    offset: int,
    preceding_fid_count: int,
) -> FidList:
    """Return the list of a directory's FIDs from `offset`, and what ended it.

    The list ends early at a FID that isn't valid, or at the limit.

    Args:
        directory_data: The directory's data.
        offset: Where the list starts in the data, in bytes.
        preceding_fid_count: How many FIDs come before `offset`, which count
            toward the limit on FIDs.
    """
    # Parse each FID in turn, while one could fit. Each takes at least
    # `FID_FIXED_SIZE_BYTES`, so the loop ends.
    fids: list[FidFields] = []
    while len(directory_data) - offset >= FID_FIXED_SIZE_BYTES:
        # If the directory holds too many FIDs, ignore the rest.
        if preceding_fid_count + len(fids) >= _DIRECTORY_MAX_FIDS:
            return FidList(fids=tuple(fids), end=FidListTooLong())

        # Parse the next FID. If it isn't valid, those after it can't be found.
        try:
            fields = parse_fid(directory_data=directory_data, offset=offset)
        except DiscFormatError as error:
            return FidList(
                fids=tuple(fids),
                end=FidListInvalid(reason=str(error)),
            )
        fids.append(fields)
        offset += fields.size_bytes

    return FidList(fids=tuple(fids), end=None)


def parse_directory_entry(
    fields: FidFields,
    partitions: tuple[UdfPartition, ...],
) -> UdfDirectoryEntry | None:
    """Return the entry a FID gives its directory.

    A FID gives no file to list for a deleted file, the parent directory, or a
    stream's implementation use data.

    Args:
        fields: The FID.
        partitions: The volume's partitions, by partition reference number.

    Returns:
        The entry, or None if the FID gives no file to list.

    Raises:
        DiscFormatError: If the file's name can't be used, or the ICB names a
            partition the volume doesn't have.
    """
    # Skip an entry that gives no file to list. A hidden file is listed all the
    # same: it's still one of the disc's files.
    if fields.characteristics & _CHARACTERISTICS_NOT_LISTED:
        return None

    # Decode the name, and check it's one a path can hold.
    name = decode_compressed_unicode(fields.file_identifier)
    if not name:
        raise DiscFormatError("the name is empty")
    if name in NAMES_RESERVED:
        raise DiscFormatError(f"the name {name!a} is reserved for paths")
    for character in _NAME_FORBIDDEN_CHARACTERS:
        if character in name:
            # The name is from the disc, so `!a` escapes anything unsafe to
            # show.
            message = f"the name {name!a} holds {character!a}"
            raise DiscFormatError(message)

    return UdfDirectoryEntry(
        name=name,
        address=parse_long_ad(
            long_ad=fields.icb,
            partitions=partitions,
        ).address,
    )


def parse_directory(
    fid_list: FidList,
    path: str,
    partitions: tuple[UdfPartition, ...],
) -> UdfDirectory:
    """Return the files a directory lists, from its FIDs.

    A FID with a bad CRC is used all the same, and logged. An entry that can't
    be used is skipped, and logged. What ended the list early is logged, as
    `FidList.end` says.

    Args:
        fid_list: The directory's FIDs, from the start of its data. Where a FID
            isn't valid or has a bad CRC, the caller first puts any better copy
            of it here.
        path: The directory's path, for messages.
        partitions: The volume's partitions, by partition reference number.
    """
    # Find the entry each FID gives.
    entries: list[UdfDirectoryEntry] = []
    folded_names: set[str] = set()
    for fid_number, fields in enumerate(fid_list.fids, start=1):
        # Use a FID with a bad CRC all the same: the caller tried other copies.
        if fields.bad_crc:
            log_bad_crc(
                identifier=TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR,
                descriptor_location=f"directory {path!a} at FID {fid_number}",
            )

        # Find the entry it gives. Skip a FID that can't be used, logging why,
        # and one that gives none.
        try:
            entry = parse_directory_entry(fields=fields, partitions=partitions)
        except DiscFormatError as error:
            _log_skipped_fid(
                path=path,
                fid_number=fid_number,
                reason=str(error),
            )
            continue
        if entry is None:
            continue

        # Skip a name already listed, ignoring case, as paths are looked up
        # ignoring case: the first stays.
        folded_name = entry.name.casefold()
        if folded_name in folded_names:
            _log_skipped_fid(
                path=path,
                fid_number=fid_number,
                reason=f"{entry.name!a} is listed already, ignoring case",
            )
            continue
        folded_names.add(folded_name)
        entries.append(entry)

    # Log what ended the list early. A FID that isn't valid leaves the list
    # partly parsed; the limit isn't marked, only logged.
    end = fid_list.end
    if isinstance(end, FidListTooLong):
        _LOGGER.warning(
            "only the first %d FIDs of UDF directory %a are used "
            "(it holds more)",
            _DIRECTORY_MAX_FIDS,
            path,
        )
    if isinstance(end, FidListInvalid):
        _LOGGER.warning(
            "UDF directory %a is invalid from FID %d (%s)",
            path,
            len(fid_list.fids) + 1,
            end.reason,
        )
    return UdfDirectory(
        entries=tuple(entries),
        partly_parsed=isinstance(end, FidListInvalid),
    )
