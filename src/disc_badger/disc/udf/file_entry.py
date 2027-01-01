# SPDX-License-Identifier: GPL-3.0-or-later
"""File Entries: what each says about its file."""

import bisect
import itertools
import math
from dataclasses import dataclass
from enum import IntEnum, unique
from functools import cached_property

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.disc_unsupported_error import DiscUnsupportedError
from disc_badger.disc.sector_source import SectorRange
from disc_badger.disc.udf.allocation_descriptor import (
    ALLOCATION_DESCRIPTOR_SIZES_BYTES,
    ALLOCATION_EMBEDDED,
    UdfExtent,
    UdfExtentRecorded,
)
from disc_badger.disc.udf.basic_types import parse_uint
from disc_badger.disc.udf.descriptor_tag import (
    TagIdentifier,
    log_bad_crc,
    parse_tag,
)
from disc_badger.disc.udf.partition import (
    BLOCK_SIZE_BYTES,
    UdfBlockAddress,
    UdfPartitionMetadata,
    describe_block,
    find_physical_lba,
)

# A File Entry, from ECMA-167 part 4 section 14.9, figure 21::
#
#     bytes 0-15     Descriptor Tag
#     bytes 16-35    ICB Tag (below)
#     bytes 36-39    Uid
#     bytes 40-43    Gid
#     bytes 44-47    Permissions
#     bytes 48-49    File Link Count
#     byte 50        Record Format
#     byte 51        Record Display Attributes
#     bytes 52-55    Record Length
#     bytes 56-63    Information Length (the file's size, in bytes)
#     bytes 64-71    Logical Blocks Recorded
#     bytes 72-83    Access Date and Time
#     bytes 84-95    Modification Date and Time
#     bytes 96-107   Attribute Date and Time
#     bytes 108-111  Checkpoint
#     bytes 112-127  Extended Attribute ICB
#     bytes 128-159  Implementation Identifier
#     bytes 160-167  Unique Id
#     bytes 168-171  Length of Extended Attributes (L_EA)
#     bytes 172-175  Length of Allocation Descriptors (L_AD)
#     bytes 176-     Extended Attributes (L_EA bytes), then Allocation
#                    Descriptors (L_AD bytes)
#
# An Extended File Entry, from section 14.17, figure 48, has the same fields up
# to byte 63, then::
#
#     bytes 64-71    Object Size
#     bytes 72-79    Logical Blocks Recorded
#     bytes 80-91    Access Date and Time
#     bytes 92-103   Modification Date and Time
#     bytes 104-115  Creation Date and Time
#     bytes 116-127  Attribute Date and Time
#     bytes 128-131  Checkpoint
#     bytes 132-135  Reserved
#     bytes 136-151  Extended Attribute ICB
#     bytes 152-167  Stream Directory ICB
#     bytes 168-199  Implementation Identifier
#     bytes 200-207  Unique Id
#     bytes 208-211  Length of Extended Attributes (L_EA)
#     bytes 212-215  Length of Allocation Descriptors (L_AD)
#     bytes 216-     Extended Attributes (L_EA bytes), then Allocation
#                    Descriptors (L_AD bytes)
#
# The ICB Tag, from section 14.6, figure 15, placed at bytes 16-35 of both::
#
#     bytes 16-19  Prior Recorded Number of Direct Entries
#     bytes 20-21  Strategy Type
#     bytes 22-23  Strategy Parameter
#     bytes 24-25  Maximum Number of Entries
#     byte 26      Reserved
#     byte 27      File Type
#     bytes 28-33  Parent ICB Location
#     bytes 34-35  Flags
#                  bits 15-3: other flags
#                  bits 2-0: how the entry gives its data's extents (0:
#                            short_ads; 1: long_ads; 2: ext_ads; 3: the data
#                            itself, in place of allocation descriptors)
_ICB_STRATEGY_TYPE_BYTES = slice(20, 22)
_ICB_FILE_TYPE_BYTE = 27
_ICB_FLAGS_BYTES = slice(34, 36)
_ICB_ALLOCATION_TYPE_MASK = 0b111
_INFORMATION_LENGTH_BYTES = slice(56, 64)

# Strategy 4 records a file's entry once, as pressed discs do. UDF allows only
# one other, 4096, which is for write-once media (UDF 2.60 section 2.3.5.1).
_ICB_STRATEGY_TYPE_4 = 4


@dataclass(frozen=True)
class _FileEntryLayout:
    """Where a kind of File Entry has the fields that differ between kinds.

    Attributes:
        extended_attributes_length_bytes: Where its Length of Extended
            Attributes is.
        allocation_descriptors_length_bytes: Where its Length of Allocation
            Descriptors is.
        extended_attributes_offset: Where its Extended Attributes start. Its
            allocation descriptors follow them.
    """

    extended_attributes_length_bytes: slice
    allocation_descriptors_length_bytes: slice
    extended_attributes_offset: int


_FILE_ENTRY_LAYOUTS = {
    TagIdentifier.FILE_ENTRY: _FileEntryLayout(
        extended_attributes_length_bytes=slice(168, 172),
        allocation_descriptors_length_bytes=slice(172, 176),
        extended_attributes_offset=176,
    ),
    TagIdentifier.EXTENDED_FILE_ENTRY: _FileEntryLayout(
        extended_attributes_length_bytes=slice(208, 212),
        allocation_descriptors_length_bytes=slice(212, 216),
        extended_attributes_offset=216,
    ),
}

# The descriptors a File Entry's block may hold: a File Entry, or an Extended
# File Entry.
FILE_ENTRY_IDENTIFIERS = tuple(_FILE_ENTRY_LAYOUTS)


# The file types Disc Badger uses: a directory's and a regular file's, from
# ECMA-167 part 4 section 14.6.6, figure 17, which describes a regular file as
# "a sequence of bytes, each of which may be randomly accessed"; and the
# metadata files', from UDF 2.60 section 2.2.13.1, among the types that figure
# leaves to other standards.
@unique
class FileType(IntEnum):
    """What a file is, from its File Entry."""

    DIRECTORY = 4
    FILE = 5
    METADATA_FILE = 250
    METADATA_MIRROR_FILE = 251


@dataclass(frozen=True)
class UdfFileEntry:
    """What a File Entry says about its file: its type, size, and data.

    Attributes:
        file_type: What the file is: a `FileType`, or another number.
        size_bytes: How many bytes the file holds: its Information Length.
        extents: Where its data is, in order. Together they hold at least
            `size_bytes`, and the data ends there. An extent is one of three
            kinds, read differently:

            - `UdfExtentRecorded`: blocks in a partition, read from the disc;
            - `UdfExtentUnrecorded`: bytes the disc doesn't record, which read
              as zeros;
            - `UdfExtentEmbedded`: the data itself, recorded in the File Entry.
    """

    file_type: int
    size_bytes: int
    extents: tuple[UdfExtent, ...]

    @cached_property
    def extent_starts(self) -> tuple[int, ...]:
        """Where each extent starts, in bytes from the start of the file."""
        sizes_bytes = (extent.size_bytes for extent in self.extents)
        return tuple(itertools.accumulate(sizes_bytes, initial=0))[:-1]

    def find_extent(self, offset: int) -> int:
        """Return the index of the extent holding byte `offset` of the file.

        Args:
            offset: A byte of the file, from its start: 0 or more, and less than
                `size_bytes`.
        """
        # Search by halves, as a crafted file may have a million extents.
        return bisect.bisect_right(self.extent_starts, offset) - 1

    def check_file_type(
        self,
        file_type: FileType,
        description: str,
    ) -> None:
        """Check the file is of `file_type`.

        Args:
            file_type: The type the file must be.
            description: The File Entry as the message names it, such as "the
                METADATA_FILE in block 8 of partition 0".

        Raises:
            DiscFormatError: If the file is of another type.
        """
        if self.file_type != file_type:
            # Name the type the File Entry gives, if it's one this reader knows,
            # or give its number.
            shown = (
                FileType(self.file_type).name
                if self.file_type in FileType
                else self.file_type
            )
            message = (
                f"{description} has file type {shown} "
                f"({file_type.name} required)"
            )
            raise DiscFormatError(message)

    def find_sectors(self, description: str) -> tuple[SectorRange, ...]:
        """Return the runs of the disc's sectors holding the file's data.

        The runs are in the file's order, each holding the sectors its part of
        the data needs; nothing is read. Data the disc doesn't record, which
        reads as zeros, and data embedded in the File Entry have no sectors of
        their own, so are left out. A run starting where the one before it ends
        is merged into it, even with such data between them.

        Args:
            description: The file as a message names it, such as "the file
                'VIDEO_TS/VTS_01_1.VOB'".

        Raises:
            DiscFormatError: If an extent before the file's last doesn't fill
                its last block, or the file has data in a block outside its
                partition.
            DiscUnsupportedError: If the file has data in a metadata partition.
        """
        sector_ranges: list[SectorRange] = []
        for extent_number, (extent, extent_start) in enumerate(
            zip(self.extents, self.extent_starts, strict=True),
            start=1,
        ):
            # Stop at the file's end: extents past it hold none of its data.
            if extent_start >= self.size_bytes:
                break

            # Raise for an extent before the file's last that doesn't fill its
            # last block: the file's data would go on partway through a sector,
            # so its sectors wouldn't follow its bytes. ECMA-167 part 4 section
            # 12.1 has every extent but a file's last fill its blocks.
            extent_end = extent_start + extent.size_bytes
            if extent_end < self.size_bytes and (
                extent.size_bytes % BLOCK_SIZE_BYTES
            ):
                message = (
                    f"extent {extent_number} of {description} is "
                    f"{extent.size_bytes} bytes (a whole number of "
                    f"{BLOCK_SIZE_BYTES}-byte blocks required, as the file "
                    "goes on after it)"
                )
                raise DiscFormatError(message)

            # Skip data with no sectors of its own.
            if not isinstance(extent, UdfExtentRecorded):
                continue

            # Raise for data in a metadata partition: each of its blocks is
            # found through the metadata file or its mirror, which may give
            # different sectors for it. A file's data is typically in a physical
            # partition.
            partition = extent.address.partition
            if isinstance(partition, UdfPartitionMetadata):
                message = (
                    f"{description} has data in "
                    f"{describe_block(extent.address)} (Disc Badger finds a "
                    "file's sectors only in a physical partition)"
                )
                raise DiscUnsupportedError(message)

            # Find the sectors of the extent's part of the file, which ends at
            # the file's end.
            part_size_bytes = min(
                extent.size_bytes,
                self.size_bytes - extent_start,
            )
            sector_count = math.ceil(part_size_bytes / BLOCK_SIZE_BYTES)
            first_lba = find_physical_lba(
                partition=partition,
                block=extent.address.block,
                block_count=sector_count,
            )

            # Add the run, merged into the last if it follows on from it. An
            # extent holds under 1 GiB, as its length has 30 bits (ECMA-167 part
            # 4 section 14.14.1.1), so a larger file takes several, typically
            # back to back.
            if sector_ranges and sector_ranges[-1].stop_lba == first_lba:
                last = sector_ranges[-1]
                sector_ranges[-1] = SectorRange(
                    first_lba=last.first_lba,
                    sector_count=last.sector_count + sector_count,
                )
                continue
            sector_ranges.append(
                SectorRange(first_lba=first_lba, sector_count=sector_count),
            )
        return tuple(sector_ranges)


@dataclass(frozen=True)
class FileEntryFields:
    """What a File Entry records in its own block, its extents not yet read.

    Its allocation descriptors stay as bytes: following them may need other
    blocks, which the file system reads.

    Attributes:
        identifier: Which kind of File Entry it is: `FILE_ENTRY` or
            `EXTENDED_FILE_ENTRY`.
        file_type: What the file is: a `FileType`, or another number.
        size_bytes: How many bytes the file holds: its Information Length.
        allocation_type: How the entry gives its data's extents, from its ICB
            Tag's flags.
        allocation_descriptors: The bytes of its Allocation Descriptors field.
            They hold short_ads or long_ads, or, with embedded data, the data
            itself.
    """

    identifier: TagIdentifier
    file_type: int
    size_bytes: int
    allocation_type: int
    allocation_descriptors: bytes


def parse_file_entry(
    entry: bytes,
    address: UdfBlockAddress,
    disc_size_bytes: int,
) -> FileEntryFields:
    """Return the fields of the File Entry in `entry`, the block at `address`.

    An Extended File Entry is parsed the same way.

    Args:
        entry: The block's bytes.
        address: Where the block is, which its tag must give.
        disc_size_bytes: How many bytes the disc holds: no file can be larger.

    Raises:
        DiscFormatError: If there's no valid File Entry there, it's one this
            reader doesn't support, it gives a size larger than
            `disc_size_bytes`, or its allocation descriptors run past its block.
    """
    # Check it's a File Entry of either kind.
    descriptor_location = describe_block(address)
    tag = parse_tag(descriptor_bytes=entry, tag_location=address.block)
    if tag is None or tag.identifier not in _FILE_ENTRY_LAYOUTS:
        names = " or ".join(
            identifier.name for identifier in _FILE_ENTRY_LAYOUTS
        )
        raise DiscFormatError(f"no {names} in {descriptor_location}")
    identifier = TagIdentifier(tag.identifier)
    layout = _FILE_ENTRY_LAYOUTS[identifier]

    # Use it even with a bad CRC, as its caller found no other copy with a good
    # one.
    if tag.bad_crc:
        log_bad_crc(
            identifier=identifier,
            descriptor_location=descriptor_location,
        )

    # Check the entry is recorded once, as on a pressed disc.
    strategy_type = parse_uint(entry[_ICB_STRATEGY_TYPE_BYTES])
    if strategy_type != _ICB_STRATEGY_TYPE_4:
        message = (
            f"unsupported ICB strategy type {strategy_type} in "
            f"{descriptor_location}"
        )
        raise DiscFormatError(message)

    # Check the file isn't larger than the disc.
    size_bytes = parse_uint(entry[_INFORMATION_LENGTH_BYTES])
    if size_bytes > disc_size_bytes:
        message = (
            f"the {identifier.name} in {descriptor_location} gives a size of "
            f"{size_bytes} bytes (the disc holds only {disc_size_bytes} bytes)"
        )
        raise DiscFormatError(message)

    # Find the allocation descriptors, after the extended attributes, and check
    # they're in the entry's block.
    start = layout.extended_attributes_offset + parse_uint(
        entry[layout.extended_attributes_length_bytes],
    )
    end = start + parse_uint(
        entry[layout.allocation_descriptors_length_bytes],
    )
    if end > len(entry):
        message = (
            f"allocation descriptors in {descriptor_location} run past the "
            "end of the block"
        )
        raise DiscFormatError(message)

    # Check the entry gives its extents in a way UDF allows.
    allocation_type = (
        parse_uint(entry[_ICB_FLAGS_BYTES]) & _ICB_ALLOCATION_TYPE_MASK
    )
    if (
        allocation_type != ALLOCATION_EMBEDDED
        and allocation_type not in ALLOCATION_DESCRIPTOR_SIZES_BYTES
    ):
        message = (
            f"unsupported allocation descriptor type {allocation_type} in "
            f"{descriptor_location}"
        )
        raise DiscFormatError(message)

    return FileEntryFields(
        identifier=identifier,
        file_type=entry[_ICB_FILE_TYPE_BYTE],
        size_bytes=size_bytes,
        allocation_type=allocation_type,
        allocation_descriptors=entry[start:end],
    )
