# SPDX-License-Identifier: GPL-3.0-or-later
"""Directories: the files each lists, by name."""

import math
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.udf.allocation_descriptor import parse_long_ad
from disc_badger.disc.udf.basic_types import (
    decode_compressed_unicode,
    parse_uint,
)
from disc_badger.disc.udf.descriptor_tag import TagIdentifier, parse_tag
from disc_badger.disc.udf.partition import UdfBlockAddress, UdfPartition

# A FID (File Identifier Descriptor), from ECMA-167 part 4 section 14.4, figure
# 12, with its File Characteristics from section 14.4.3, figure 13::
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

# Names that mean this directory and its parent in a path, so can't name a file:
# code joining names into paths would go somewhere else.
_NAMES_RESERVED = (".", "..")


@dataclass(frozen=True)
class FidFields:
    """What a FID records: one entry of a directory."""

    bad_crc: bool
    """Whether the descriptor's CRC is wrong."""
    characteristics: int
    """Its File Characteristics."""
    icb: bytes
    """Its ICB: a long_ad, giving where the file's File Entry is."""
    file_identifier: bytes
    """Its File Identifier: the file's name, in OSTA Compressed Unicode."""
    size_bytes: int
    """How many bytes the FID takes, its padding included.

    The next FID starts that many bytes after this one's start.
    """


@dataclass(frozen=True)
class UdfDirectoryEntry:
    """One file a directory lists: its name, and where its File Entry is."""

    name: str
    """The file's name, as the disc records it."""
    address: UdfBlockAddress
    """Where the file's File Entry is."""


@dataclass(frozen=True)
class UdfDirectory:
    """The files a directory lists."""

    entries: tuple[UdfDirectoryEntry, ...]
    """Its entries, in the order the directory records them.

    No two have the same name, ignoring case.
    """
    partly_parsed: bool
    """Whether a FID that isn't valid ended the list early.

    The files recorded after it are missing. A list the limit on FIDs ends early
    isn't marked: the limit is logged instead.
    """


def parse_fid(
    directory_data: bytes,
    offset: int,
) -> FidFields:
    """Return the FID at `offset` in a directory's data.

    At least FID_FIXED_SIZE_BYTES of `directory_data` must follow `offset`.
    Raise DiscFormatError if the FID runs past the data, or there's no valid FID
    there.
    """
    # Find the File Identifier, after the Implementation Use, and the end of the
    # FID: its padding takes it to a multiple of 4 bytes. Check the data holds
    # the whole FID, padding included, as its CRC covers that (UDF 2.60 section
    # 2.2.1.2).
    descriptor_name = TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR.descriptor_name
    fixed_fields = directory_data[offset : offset + FID_FIXED_SIZE_BYTES]
    identifier_start = (
        offset
        + FID_FIXED_SIZE_BYTES
        + parse_uint(fixed_fields[_FID_IMPLEMENTATION_USE_LENGTH_BYTES])
    )
    identifier_end = (
        identifier_start + fixed_fields[_FID_IDENTIFIER_LENGTH_BYTE]
    )
    size_bytes = (
        math.ceil((identifier_end - offset) / _FID_ALIGNMENT_SIZE_BYTES)
        * _FID_ALIGNMENT_SIZE_BYTES
    )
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
        directory_data[offset : offset + size_bytes],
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


def parse_directory_entry(
    fields: FidFields,
    partitions: tuple[UdfPartition, ...],
) -> UdfDirectoryEntry | None:
    """Return the entry a FID gives its directory.

    None if it gives no file to list: a deleted file, the parent directory, or a
    stream's implementation use data. Raise DiscFormatError if the file's name
    can't be used, or the ICB names a partition the volume doesn't have.
    """
    # Skip an entry that gives no file to list. A hidden file is listed all the
    # same: it's still one of the disc's files.
    if fields.characteristics & _CHARACTERISTICS_NOT_LISTED:
        return None

    # Decode the name, and check it's one a path can hold.
    name = decode_compressed_unicode(fields.file_identifier)
    if not name:
        raise DiscFormatError("the name is empty")
    if name in _NAMES_RESERVED:
        raise DiscFormatError(f"the name {name!a} is reserved for paths")
    for character in _NAME_FORBIDDEN_CHARACTERS:
        if character in name:
            # The name is from the disc, so `!a` escapes anything unsafe to
            # show.
            message = f"the name {name!a} holds {character!a}"
            raise DiscFormatError(message)

    return UdfDirectoryEntry(
        name=name,
        address=parse_long_ad(fields.icb, partitions=partitions).address,
    )
