# SPDX-License-Identifier: GPL-3.0-or-later
"""The file system: the volume's files, found from its root directory."""

import logging
import math
from dataclasses import dataclass

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.sector_source import (
    SECTOR_SIZE_BYTES,
    SectorSource,
    UnreadError,
)
from disc_badger.disc.udf.allocation_descriptor import (
    ALLOCATION_EMBEDDED,
    UdfExtent,
    UdfExtentEmbedded,
    UdfExtentRecorded,
    UdfExtentUnrecorded,
    parse_allocation_descriptors,
    parse_long_ad,
)
from disc_badger.disc.udf.basic_types import parse_uint
from disc_badger.disc.udf.descriptor_tag import (
    Tag,
    TagIdentifier,
    log_bad_crc,
    parse_tag,
)
from disc_badger.disc.udf.directory import (
    DIRECTORY_MAX_SIZE_BYTES,
    FID_FIXED_SIZE_BYTES,
    FidFields,
    FidList,
    FidListInvalid,
    UdfDirectory,
    parse_directory,
    parse_fid,
    parse_fid_list,
    parse_fid_size,
)
from disc_badger.disc.udf.file_entry import (
    FILE_ENTRY_IDENTIFIERS,
    FileType,
    UdfFileEntry,
    parse_file_entry,
)
from disc_badger.disc.udf.partition import (
    BLOCK_SIZE_BYTES,
    UdfBlockAddress,
    UdfPartition,
    UdfPartitionMetadata,
    UdfPartitionPhysical,
    describe_block,
    find_physical_lba,
)
from disc_badger.disc.udf.volume import UdfVolume, read_volume

_LOGGER = logging.getLogger(__name__)

# An Allocation Extent Descriptor, from ECMA-167 part 4 section 14.5, figure 14,
# with the allocation descriptors after it, where UDF 2.60 section 2.3.11 puts
# them::
#
#     bytes 0-15   Descriptor Tag
#     bytes 16-19  Previous Allocation Extent Location
#     bytes 20-23  Length of Allocation Descriptors (L_AD)
#     bytes 24-    Allocation Descriptors (L_AD bytes)
_AED_ALLOCATION_DESCRIPTORS_LENGTH_BYTES = slice(20, 24)
_AED_ALLOCATION_DESCRIPTORS_OFFSET = 24

# Bound the Allocation Extent Descriptors read for one file, as the disc is
# untrusted input. A real disc's file typically needs none, as its File Entry
# holds over a hundred extents. Most files take only a few, each up to just
# under 1 GiB (UDF 2.60 section 2's table). A file a Blu-ray interleaves with
# another takes more, and may need tens. The standards let a file take as many
# extents as it has blocks. Each Allocation Extent Descriptor fits in one block
# (the same table), so holds at most 253 extents, or 126 in the longer form a
# Blu-ray uses. The limit allows about half a million: a 100 GB file in extents
# of about 200 kB on average.
_FILE_MAX_ALLOCATION_EXTENT_DESCRIPTORS = 4096

# The File Set Descriptor, from ECMA-167 part 4 section 14.1, figure 9::
#
#     bytes 0-15     Descriptor Tag
#     bytes 16-27    Recording Date and Time
#     bytes 28-29    Interchange Level
#     bytes 30-31    Maximum Interchange Level
#     bytes 32-35    Character Set List
#     bytes 36-39    Maximum Character Set List
#     bytes 40-43    File Set Number
#     bytes 44-47    File Set Descriptor Number
#     bytes 48-111   Logical Volume Identifier Character Set
#     bytes 112-239  Logical Volume Identifier
#     bytes 240-303  File Set Character Set
#     bytes 304-335  File Set Identifier
#     bytes 336-367  Copyright File Identifier
#     bytes 368-399  Abstract File Identifier
#     bytes 400-415  Root Directory ICB (a long_ad: where the root directory's
#                    File Entry is)
#     bytes 416-447  Domain Identifier
#     bytes 448-463  Next Extent
#     bytes 464-479  System Stream Directory ICB
#     bytes 480-511  Reserved
#
# Its extent holds a sequence of them, which a Terminating Descriptor or the
# extent's end ends (part 4 section 8.3.1). UDF 2.60 section 2.3.2 allows just
# one, except on some write-once media, which may record several file sets.
_ROOT_DIRECTORY_ICB_BYTES = slice(400, 416)

# Bound the blocks read looking for the File Set Descriptor, as the disc is
# untrusted input. A disc typically records it in the extent's first block,
# followed by a Terminating Descriptor. The limit leaves room for 15 blocks
# before it that aren't File Set Descriptors.
_FILE_SET_MAX_BLOCKS = 16


def _parse_expected_tag(
    descriptor_bytes: bytes,
    address: UdfBlockAddress,
    identifiers: tuple[TagIdentifier, ...],
) -> Tag | None:
    """Return the tag of the descriptor at `address`, if it's one expected.

    Args:
        descriptor_bytes: The descriptor.
        address: Where the descriptor is, which its tag must give.
        identifiers: The descriptors expected.

    Returns:
        The tag, or None if it isn't valid or names a descriptor not expected.
    """
    tag = parse_tag(
        descriptor_bytes=descriptor_bytes,
        tag_location=address.block,
    )
    if tag is None or tag.identifier not in identifiers:
        return None
    return tag


@dataclass(frozen=True)
class _MetadataFile:
    """Where the blocks of the metadata file, or of its mirror, are.

    Attributes:
        file_entry: Its File Entry: its size, and its extents. Its block b is b
            blocks into them.
        first_lbas: The first sector of each of its extents; None for one that
            isn't recorded, which has no sectors.
    """

    file_entry: UdfFileEntry
    first_lbas: tuple[int | None, ...]

    def find_lba(self, block: int) -> int | None:
        """Return the sector holding the file's block `block`.

        The file has no sector for a block past its end, or in an extent that
        isn't recorded.

        Args:
            block: The block's number in the file, from 0.

        Returns:
            The sector, or None if the file has none.
        """
        # Check the block is in the file. Its extents hold the whole file, so
        # one of them holds the block.
        offset = block * BLOCK_SIZE_BYTES
        if offset >= self.file_entry.size_bytes:
            return None

        # Find the extent holding the block. If it isn't recorded, it has no
        # sectors.
        index = self.file_entry.find_extent(offset)
        first_lba = self.first_lbas[index]
        if first_lba is None:
            return None

        extent_offset = offset - self.file_entry.extent_starts[index]
        return first_lba + extent_offset // BLOCK_SIZE_BYTES


class UdfFileSystem:
    """A disc's UDF file system: its volume, and the files in it.

    Reading it finds the root directory; each File Entry, and each file's data,
    is read when asked for.

    Attributes:
        volume: What the volume's descriptors say about it.
        root_address: Where the root directory's File Entry is.
    """

    volume: UdfVolume
    root_address: UdfBlockAddress

    def __init__(self, source: SectorSource) -> None:
        """Read the file system's volume, and find its root directory.

        Args:
            source: The disc's sectors.

        Raises:
            UnreadError: If a sector the volume's descriptors or the File Set
                Descriptor need wasn't read.
            DiscFormatError: If the volume's descriptors or the File Set
                Descriptor aren't valid.
        """
        self._source = source
        # Each metadata partition's metadata file and mirror, each read when a
        # block first needs it: a `_MetadataFile`, or the error that makes it
        # unusable, kept so it isn't read again.
        self._metadata_files: dict[
            tuple[UdfPartitionMetadata, FileType],
            _MetadataFile | UnreadError | DiscFormatError,
        ] = {}
        # The metadata file being read for each metadata partition, if any, so
        # one whose descriptors lead back into the partition it maps is caught.
        self._metadata_files_reading: dict[UdfPartitionMetadata, FileType] = {}
        # The sector each block of a metadata partition was first read from, so
        # the mirror's copy in a sector of its own can be told from it.
        self._metadata_block_lbas: dict[UdfBlockAddress, int] = {}
        # For each block of a metadata partition, why the metadata file's copy
        # wasn't read, or None if it was, or there's none to read. If the copy
        # read instead, the mirror's, can't be used, this is raised, as another
        # attempt may read the metadata file's.
        self._metadata_block_unread: dict[
            UdfBlockAddress,
            UnreadError | None,
        ] = {}
        self.volume = read_volume(source)
        self.root_address = self._read_root_address()

    def _read_metadata_file(
        self,
        partition: UdfPartitionPhysical,
        block: int,
        file_type: FileType,
    ) -> _MetadataFile:
        """Return where a metadata file's blocks are, from its File Entry.

        Args:
            partition: The partition holding its File Entry, and its data.
            block: The block of `partition` holding its File Entry.
            file_type: Which file it must be: the metadata file or its mirror.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If there's no valid File Entry of `file_type`
                there, or the file's data isn't all in blocks of `partition`.
        """
        # Read the File Entry, and check it's of the file expected.
        address = UdfBlockAddress(partition=partition, block=block)
        file_entry = self.read_file_entry(address)
        name = file_type.name
        file_entry.check_file_type(
            file_type=file_type,
            description=f"the {name} in {describe_block(address)}",
        )

        # Find the first sector of each extent. They must be blocks of the File
        # Entry's partition (UDF 2.60 section 2.2.13.1): finding a metadata
        # partition's block needs this file. An extent that isn't recorded has
        # no sectors.
        first_lbas: list[int | None] = []
        for extent in file_entry.extents:
            if isinstance(extent, UdfExtentUnrecorded):
                first_lbas.append(None)
                continue
            if (
                not isinstance(extent, UdfExtentRecorded)
                or extent.address.partition != partition
            ):
                message = f"the {name}'s data isn't in blocks of its partition"
                raise DiscFormatError(message)
            first_lbas.append(
                find_physical_lba(
                    partition=partition,
                    block=extent.address.block,
                    block_count=extent.block_count,
                ),
            )
        return _MetadataFile(
            file_entry=file_entry,
            first_lbas=tuple(first_lbas),
        )

    def _find_metadata_file(
        self,
        partition: UdfPartitionMetadata,
        file_type: FileType,
    ) -> _MetadataFile:
        """Return a metadata partition's metadata file or mirror.

        It's read the first time it's needed. If it can't be used, each later
        request raises the same error again.

        Args:
            partition: The metadata partition.
            file_type: Which file to return: the metadata file or its mirror.

        Raises:
            UnreadError: If a sector it needs wasn't read, as for
                `_read_metadata_file`.
            DiscFormatError: If it isn't valid, as for `_read_metadata_file`.
        """
        # If the file was read already, use it, or raise again why it couldn't
        # be used.
        key = (partition, file_type)
        known = self._metadata_files.get(key)
        if isinstance(known, (UnreadError, DiscFormatError)):
            # Raise it without the frames of its earlier raises, which would
            # otherwise pile up with each block read.
            raise known.with_traceback(None)
        if known is not None:
            return known

        # Read it, noting that it's being read, so descriptors that lead back
        # into the partition it maps are caught.
        block = (
            partition.metadata_file_block
            if file_type == FileType.METADATA_FILE
            else partition.mirror_file_block
        )
        self._metadata_files_reading[partition] = file_type
        try:
            metadata_file = self._read_metadata_file(
                partition=partition.physical_partition,
                block=block,
                file_type=file_type,
            )
        except (UnreadError, DiscFormatError) as error:
            # Keep why it can't be used, and log it, as the other copy may stand
            # in.
            _LOGGER.warning(
                "UDF %s can't be used (%s)",
                file_type.name,
                error,
            )
            self._metadata_files[key] = error
            raise
        finally:
            del self._metadata_files_reading[partition]

        # Keep it for the next block.
        self._metadata_files[key] = metadata_file
        return metadata_file

    def _read_metadata_block(
        self,
        partition: UdfPartitionMetadata,
        block: int,
    ) -> bytes:
        """Return a metadata block, from the first copy that can be read.

        The metadata file's is tried first, then the mirror's.

        Args:
            partition: The metadata partition.
            block: The block's number in the partition.

        Raises:
            UnreadError: If neither copy can be read, and a sector one needs
                wasn't read.
            DiscFormatError: If neither file can be used or has the block, or
                the partition's metadata file is being read, as its descriptors
                lead back into the partition it maps.
        """
        # Check no metadata file of the partition is being read, which would
        # mean its descriptors lead back into the partition it maps.
        file_type_reading = self._metadata_files_reading.get(partition)
        if file_type_reading is not None:
            name = file_type_reading.name
            message = f"the {name}'s descriptors are in the partition it maps"
            raise DiscFormatError(message)

        # Read the block's sector through the metadata file, then through the
        # mirror. Skip a file that can't be used or has no sector for the block,
        # and a sector already tried, as a mirror without its own copy gives the
        # same sectors.
        errors: list[UnreadError | DiscFormatError] = []
        usable_file_count = 0
        tried_lbas: set[int] = set()
        for file_type in (
            FileType.METADATA_FILE,
            FileType.METADATA_MIRROR_FILE,
        ):
            try:
                metadata_file = self._find_metadata_file(
                    partition=partition,
                    file_type=file_type,
                )
            except (UnreadError, DiscFormatError) as error:
                errors.append(error)
                continue
            usable_file_count += 1
            lba = metadata_file.find_lba(block)
            if lba is None or lba in tried_lbas:
                continue
            tried_lbas.add(lba)
            try:
                copy = self._source.read(lba=lba, count=1)
            except UnreadError as error:
                errors.append(error)
                continue

            # Keep the sector the copy was read from, and if the metadata file's
            # copy wasn't read, why. Only the metadata file is tried before the
            # mirror, so `errors` holds at most one error, the metadata file's.
            # Both are set on each read, so they agree with the latest.
            address = UdfBlockAddress(partition=partition, block=block)
            self._metadata_block_lbas[address] = lba
            self._metadata_block_unread[address] = (
                errors[0]
                if errors and isinstance(errors[0], UnreadError)
                else None
            )
            return copy

        # Nothing could be read. If a sector wasn't read, report it, as another
        # attempt might read it; or if neither file can be used, why the
        # metadata file can't.
        unread = [error for error in errors if isinstance(error, UnreadError)]
        if unread:
            raise unread[0]
        if usable_file_count == 0:
            raise errors[0]
        message = f"metadata block {block} isn't recorded in the metadata file"
        raise DiscFormatError(message)

    def _read_blocks(
        self,
        address: UdfBlockAddress,
        block_count: int,
    ) -> bytes:
        """Return `block_count` blocks of a partition, starting at `address`.

        Args:
            address: The first block's address.
            block_count: How many blocks to read, 1 or more.

        Raises:
            UnreadError: If a sector they need wasn't read.
            DiscFormatError: If a block can't be found.
        """
        # A metadata partition's blocks may be anywhere on the disc, so read
        # them one at a time, each from the first copy that can be read.
        partition = address.partition
        if isinstance(partition, UdfPartitionMetadata):
            return b"".join(
                self._read_metadata_block(
                    partition=partition,
                    block=address.block + index,
                )
                for index in range(block_count)
            )

        # A physical partition's blocks are consecutive sectors.
        lba = find_physical_lba(
            partition=partition,
            block=address.block,
            block_count=block_count,
        )
        return self._source.read(lba=lba, count=block_count)

    def _read_mirror_block(self, address: UdfBlockAddress) -> bytes | None:
        """Return the mirror's copy of a block, from a sector of its own.

        There's none to read if the block isn't in a metadata partition, the
        mirror isn't valid or doesn't record the block, or the mirror gives the
        sector the block was read from.

        Args:
            address: The block's address. The block must have been read already.

        Returns:
            The copy, or None if there's none to read.

        Raises:
            UnreadError: If the mirror's sector for the block, or for its own
                File Entry, wasn't read, or if the block was read from the
                mirror as the metadata file's copy wasn't read.
        """
        # A physical partition records each block once.
        partition = address.partition
        if not isinstance(partition, UdfPartitionMetadata):
            return None

        # If the block was read from the mirror as the metadata file's copy
        # wasn't read, raise why, without the frames of its earlier raise: that
        # copy is the only other, and another attempt may read it.
        unread = self._metadata_block_unread.get(address)
        if unread is not None:
            raise unread.with_traceback(None)

        # Find the sector the mirror gives the block. If the mirror isn't valid,
        # it has no copy; if its File Entry wasn't read, raise, as another
        # attempt may read it. If the sector is the one the block was read from,
        # the mirror has no copy of its own.
        try:
            mirror_file = self._find_metadata_file(
                partition=partition,
                file_type=FileType.METADATA_MIRROR_FILE,
            )
        except DiscFormatError:
            return None
        mirror_lba = mirror_file.find_lba(address.block)
        if (
            mirror_lba is None
            or mirror_lba == self._metadata_block_lbas[address]
        ):
            return None

        return self._source.read(lba=mirror_lba, count=1)

    def _read_descriptor_block(
        self,
        address: UdfBlockAddress,
        identifiers: tuple[TagIdentifier, ...],
    ) -> bytes:
        """Return the block at `address`, preferring a copy of a kind expected.

        In a metadata partition, if the first copy's tag isn't valid, names a
        descriptor not in `identifiers`, or has a bad CRC, the mirror's copy is
        read. If the mirror's tag is valid and in `identifiers`, its copy is
        returned where the first copy's tag can't be used, or where the mirror's
        names the same descriptor with a good CRC. In every other case the first
        copy is returned, which may hold none of `identifiers`, so the caller
        checks the tag.

        Args:
            address: The block's address.
            identifiers: The kinds of descriptor expected in the block.

        Raises:
            UnreadError: If a sector it needs wasn't read, the other copy's
                included when the first copy's tag can't be used.
            DiscFormatError: If the block can't be found.
        """
        # Read the block. In a metadata partition, `_read_blocks` reads the
        # mirror's copy if the metadata file's sector can't be read. If the copy
        # read has a tag expected and a good CRC, use it.
        first_copy = self._read_blocks(address=address, block_count=1)
        first_tag = _parse_expected_tag(
            descriptor_bytes=first_copy,
            address=address,
            identifiers=identifiers,
        )
        if first_tag is not None and not first_tag.bad_crc:
            return first_copy

        # Read the mirror's copy. If the other copy wasn't read (the mirror's,
        # or the metadata file's where the first copy is the mirror's): if the
        # first copy's tag is one expected, use that copy with its bad CRC; if
        # it isn't, raise, as another attempt may read the other copy. If the
        # mirror has no copy of its own, as in a physical partition, use the
        # first.
        try:
            mirror_copy = self._read_mirror_block(address)
        except UnreadError:
            if first_tag is None:
                raise
            return first_copy
        if mirror_copy is None:
            return first_copy

        # If the mirror's tag isn't one expected, use the first copy.
        mirror_tag = _parse_expected_tag(
            descriptor_bytes=mirror_copy,
            address=address,
            identifiers=identifiers,
        )
        if mirror_tag is None:
            return first_copy

        # If the first copy's tag is one expected, and the mirror's names
        # another descriptor or has a bad CRC too, use the first copy: a
        # descriptor with a bad CRC can still be used, and another kind of
        # descriptor isn't a copy of it.
        if first_tag is not None and (
            mirror_tag.bad_crc or mirror_tag.identifier != first_tag.identifier
        ):
            return first_copy

        # Use the mirror's copy, as the first was recorded wrongly.
        return mirror_copy

    def _read_allocation_extent(self, extent: UdfExtentRecorded) -> bytes:
        """Return the allocation descriptors in an Allocation Extent Descriptor.

        Args:
            extent: The extent the Allocation Extent Descriptor is in.

        Raises:
            UnreadError: If a sector it needs wasn't read, the other copy's
                included when the first copy's tag isn't valid.
            DiscFormatError: If the block can't be found, the descriptor isn't
                valid, or its descriptors run past its extent.
        """
        # Read the descriptor, and check it is one.
        address = extent.address
        descriptor_location = describe_block(address)
        aed = self._read_descriptor_block(
            address=address,
            identifiers=(TagIdentifier.ALLOCATION_EXTENT_DESCRIPTOR,),
        )
        tag = parse_tag(descriptor_bytes=aed, tag_location=address.block)
        if (
            tag is None
            or tag.identifier != TagIdentifier.ALLOCATION_EXTENT_DESCRIPTOR
        ):
            name = TagIdentifier.ALLOCATION_EXTENT_DESCRIPTOR.name
            raise DiscFormatError(f"no {name} in {descriptor_location}")

        # Use it even with a bad CRC, as no other copy has a good one.
        if tag.bad_crc:
            log_bad_crc(
                identifier=TagIdentifier.ALLOCATION_EXTENT_DESCRIPTOR,
                descriptor_location=descriptor_location,
            )

        # Check its allocation descriptors fit in its extent.
        end = _AED_ALLOCATION_DESCRIPTORS_OFFSET + parse_uint(
            aed[_AED_ALLOCATION_DESCRIPTORS_LENGTH_BYTES],
        )
        if end > min(len(aed), extent.size_bytes):
            message = (
                f"allocation descriptors in {descriptor_location} run past "
                "their extent"
            )
            raise DiscFormatError(message)
        return aed[_AED_ALLOCATION_DESCRIPTORS_OFFSET:end]

    def _read_extents(
        self,
        descriptors: bytes,
        allocation_type: int,
        partition: UdfPartition,
        descriptor_location: str,
    ) -> tuple[UdfExtentRecorded | UdfExtentUnrecorded, ...]:
        """Return the extents a File Entry's allocation descriptors give.

        Where the list continues in Allocation Extent Descriptors, they're read
        too.

        Args:
            descriptors: The File Entry's allocation descriptors.
            allocation_type: How they're recorded, as the File Entry's ICB Tag
                says: short_ads or long_ads.
            partition: The File Entry's partition.
            descriptor_location: Where the File Entry is, for messages.

        Raises:
            UnreadError: If a sector they need wasn't read.
            DiscFormatError: If they're invalid, lead back to one already read,
                or are too many.
        """
        # Read each list in turn. Each one it continues in is checked against
        # the limit before it's read, so the loop ends.
        extents: list[UdfExtentRecorded | UdfExtentUnrecorded] = []
        read_addresses: set[UdfBlockAddress] = set()
        list_location = descriptor_location
        while True:
            # Read the extents in this list. If the list doesn't continue,
            # they're all.
            allocation_descriptors = parse_allocation_descriptors(
                descriptors=descriptors,
                allocation_type=allocation_type,
                partition=partition,
                partitions=self.volume.partitions,
                descriptor_location=list_location,
            )
            extents += allocation_descriptors.extents
            next_extent = allocation_descriptors.next_extent
            if next_extent is None:
                return tuple(extents)

            # If the list continues past the limit, or leads back to one already
            # read, raise.
            if len(read_addresses) == _FILE_MAX_ALLOCATION_EXTENT_DESCRIPTORS:
                name = TagIdentifier.ALLOCATION_EXTENT_DESCRIPTOR.name
                message = (
                    f"the allocation descriptors in {descriptor_location} "
                    f"continue in too many {name} blocks (at most "
                    f"{_FILE_MAX_ALLOCATION_EXTENT_DESCRIPTORS} allowed)"
                )
                raise DiscFormatError(message)
            list_location = describe_block(next_extent.address)
            if next_extent.address in read_addresses:
                message = f"allocation descriptors lead back to {list_location}"
                raise DiscFormatError(message)
            read_addresses.add(next_extent.address)

            # Continue in the next list, whose descriptors are the same kind. A
            # short_ad's extent is in the partition of the list holding it, so
            # every list of short_ads is in the File Entry's partition.
            descriptors = self._read_allocation_extent(next_extent)

    def _read_extent(
        self,
        extent: UdfExtent,
        start: int,
        stop: int,
    ) -> bytes:
        """Return the bytes of an extent from `start` up to `stop`.

        Args:
            extent: The extent.
            start: Where the bytes start, in bytes from the extent's start.
            stop: Where they stop, in bytes from the extent's start: more than
                `start`, and at most the extent's size.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If a block it needs can't be found.
        """
        # An extent that isn't recorded reads as zeros, and embedded data is
        # already at hand.
        if isinstance(extent, UdfExtentUnrecorded):
            return bytes(stop - start)
        if isinstance(extent, UdfExtentEmbedded):
            return extent.data[start:stop]

        # Read the blocks holding the bytes, and cut the bytes from them.
        first_block = start // BLOCK_SIZE_BYTES
        block_count = math.ceil(stop / BLOCK_SIZE_BYTES) - first_block
        address = UdfBlockAddress(
            partition=extent.address.partition,
            block=extent.address.block + first_block,
        )
        blocks = self._read_blocks(address=address, block_count=block_count)
        skip_size_bytes = start - first_block * BLOCK_SIZE_BYTES
        return blocks[skip_size_bytes : skip_size_bytes + stop - start]

    def _read_mirror_range(
        self,
        directory: UdfFileEntry,
        directory_data: bytes,
        offset: int,
        size_bytes: int,
        mirror_blocks: dict[UdfBlockAddress, bytes | UnreadError | None],
    ) -> bytes:
        """Return the mirror's copy of `size_bytes` of a directory's data.

        A part of the range the mirror doesn't record in a sector of its own
        keeps the bytes in `directory_data`, as first read.

        Args:
            directory: The directory's File Entry.
            directory_data: The directory's data, as first read.
            offset: Where the range starts in the data, in bytes.
            size_bytes: How many bytes the range holds. It must all be in
                `directory_data`.
            mirror_blocks: What `_read_mirror_block` gave for each block, a copy
                or None, or the UnreadError it raised, so each is read once.
                Blocks read are added to it.

        Raises:
            UnreadError: If a sector the range needs wasn't read: the mirror's,
                or the metadata file's for a block read from the mirror instead.
        """
        # Go through the range one piece at a time: the part of it in one block
        # of one extent. Each piece moves at least a byte on, so the loop ends.
        end = offset + size_bytes
        copy = bytearray(directory_data[offset:end])
        position = offset
        while position < end:
            # Find the piece starting at `position`.
            index = directory.find_extent(position)
            extent = directory.extents[index]
            extent_offset = position - directory.extent_starts[index]
            block_offset = extent_offset % BLOCK_SIZE_BYTES
            piece_size_bytes = min(
                end - position,
                extent.size_bytes - extent_offset,
                BLOCK_SIZE_BYTES - block_offset,
            )
            copy_offset = position - offset
            position += piece_size_bytes

            # Skip a piece not recorded in blocks, or whose block the mirror
            # doesn't record in a sector of its own.
            if not isinstance(extent, UdfExtentRecorded):
                continue
            address = UdfBlockAddress(
                partition=extent.address.partition,
                block=extent.address.block + extent_offset // BLOCK_SIZE_BYTES,
            )
            if address not in mirror_blocks:
                try:
                    mirror_blocks[address] = self._read_mirror_block(address)
                except UnreadError as error:
                    mirror_blocks[address] = error
            block_copy = mirror_blocks[address]
            if block_copy is None:
                continue

            # If the block's other copy wasn't read, raise, without the frames
            # of an earlier raise of the same error.
            if isinstance(block_copy, UnreadError):
                raise block_copy.with_traceback(None)

            # Use the mirror's copy of the piece.
            copy[copy_offset : copy_offset + piece_size_bytes] = block_copy[
                block_offset : block_offset + piece_size_bytes
            ]
        return bytes(copy)

    def _read_mirror_fid(
        self,
        directory: UdfFileEntry,
        directory_data: bytes,
        offset: int,
        expected_size_bytes: int | None,
        mirror_blocks: dict[UdfBlockAddress, bytes | UnreadError | None],
    ) -> FidFields | None:
        """Return the mirror's copy of the FID at `offset`, if it's a FID.

        The copy isn't a valid FID where the first copy isn't one and the mirror
        records none of the FID in sectors of its own.

        Args:
            directory: The directory's File Entry.
            directory_data: The directory's data, as first read.
            offset: Where the FID starts in the data, in bytes. The FID's fixed
                fields must all be in `directory_data`.
            expected_size_bytes: How long the copy must be, or None for as long
                as its own fields say.
            mirror_blocks: What `_read_mirror_block` gave for each block, as for
                `_read_mirror_range`.

        Returns:
            The copy, or None if it isn't a valid FID of that size.

        Raises:
            UnreadError: If a sector it needs wasn't read, as for
                `_read_mirror_range`.
        """
        # Find the copy's size from its own fixed fields, as the first copy's
        # may be wrong. If it isn't the size asked for, or runs past the
        # directory's data, the copy can't be used.
        fixed_fields = self._read_mirror_range(
            directory=directory,
            directory_data=directory_data,
            offset=offset,
            size_bytes=FID_FIXED_SIZE_BYTES,
            mirror_blocks=mirror_blocks,
        )
        copy_size_bytes = parse_fid_size(fixed_fields)
        if (
            expected_size_bytes is not None
            and copy_size_bytes != expected_size_bytes
        ) or offset + copy_size_bytes > len(directory_data):
            return None

        # Read the whole copy, and check it's a FID.
        copy = self._read_mirror_range(
            directory=directory,
            directory_data=directory_data,
            offset=offset,
            size_bytes=copy_size_bytes,
            mirror_blocks=mirror_blocks,
        )
        try:
            mirror_fields = parse_fid(directory_data=copy, offset=0)
        except DiscFormatError:
            return None
        return mirror_fields

    def _use_mirror_if_bad_crc(
        self,
        directory: UdfFileEntry,
        directory_data: bytes,
        offset: int,
        fields: FidFields,
        mirror_blocks: dict[UdfBlockAddress, bytes | UnreadError | None],
    ) -> FidFields:
        """Return the FID at `offset`, with the mirror's copy as a fallback.

        If the first copy's CRC is bad, the mirror's copy is read, and if it's a
        FID of the same size with a good CRC, it's returned instead.

        Args:
            directory: The directory's File Entry.
            directory_data: The directory's data, as first read.
            offset: Where the FID starts in the data, in bytes.
            fields: The FID's first copy.
            mirror_blocks: What `_read_mirror_block` gave for each block, as for
                `_read_mirror_range`.
        """
        # Keep a FID with a good CRC.
        if not fields.bad_crc:
            return fields

        # Read the mirror's copy, of the same size: one of another size would
        # move the FIDs after it, which were found where the first copy's size
        # puts them. If the other copy wasn't read, keep the first copy, which
        # can be used all the same.
        try:
            mirror_fields = self._read_mirror_fid(
                directory=directory,
                directory_data=directory_data,
                offset=offset,
                expected_size_bytes=fields.size_bytes,
                mirror_blocks=mirror_blocks,
            )
        except UnreadError:
            return fields

        # If the mirror's copy is a FID with a good CRC, use it, as the first
        # copy was recorded wrongly; if it isn't, keep the first copy.
        if mirror_fields is None or mirror_fields.bad_crc:
            return fields
        return mirror_fields

    def _read_root_address(self) -> UdfBlockAddress:
        """Return where the File Set Descriptor says the root directory is.

        Raises:
            UnreadError: If a sector a block searched needs wasn't read, the
                other copy's included where the first copy's tag isn't valid.
            DiscFormatError: If a block of the File Set Descriptor's extent
                can't be found, there's no File Set Descriptor, or the one found
                gives no root directory or names a partition the volume doesn't
                have.
        """
        file_set_extent = self.volume.file_set_extent
        start = file_set_extent.address
        block_count = min(file_set_extent.block_count, _FILE_SET_MAX_BLOCKS)
        for index in range(block_count):
            # Read the extent's next block.
            address = UdfBlockAddress(
                partition=start.partition,
                block=start.block + index,
            )
            descriptor_bytes = self._read_descriptor_block(
                address=address,
                identifiers=(
                    TagIdentifier.FILE_SET_DESCRIPTOR,
                    TagIdentifier.TERMINATING_DESCRIPTOR,
                ),
            )

            # Skip a block that isn't a File Set Descriptor, and stop at the end
            # of the sequence.
            tag = parse_tag(
                descriptor_bytes=descriptor_bytes,
                tag_location=address.block,
            )
            if tag is None:
                continue
            if tag.identifier == TagIdentifier.TERMINATING_DESCRIPTOR:
                break
            if tag.identifier != TagIdentifier.FILE_SET_DESCRIPTOR:
                continue

            # Use the first File Set Descriptor, as only some write-once media
            # record more than one. If no other copy has a good CRC, use it even
            # with a bad one. Check it names a root directory.
            if tag.bad_crc:
                log_bad_crc(
                    identifier=TagIdentifier.FILE_SET_DESCRIPTOR,
                    descriptor_location=describe_block(address),
                )
            root_extent = parse_long_ad(
                long_ad=descriptor_bytes[_ROOT_DIRECTORY_ICB_BYTES],
                partitions=self.volume.partitions,
            )
            if root_extent.size_bytes == 0:
                raise DiscFormatError("no root directory")
            return root_extent.address

        name = TagIdentifier.FILE_SET_DESCRIPTOR.name
        raise DiscFormatError(f"no {name}")

    def read_file_entry(self, address: UdfBlockAddress) -> UdfFileEntry:
        """Return what the File Entry at `address` says about its file.

        An Extended File Entry is read the same way.

        Args:
            address: Where the File Entry is.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If there's no valid File Entry there, a block it
                needs can't be found, its extents don't hold the whole file, or
                its allocation descriptors aren't valid, lead back to one
                already read, or are too many.
        """
        # Read the entry's block, and parse the File Entry in it.
        descriptor_location = describe_block(address)
        fields = parse_file_entry(
            entry=self._read_descriptor_block(
                address=address,
                identifiers=FILE_ENTRY_IDENTIFIERS,
            ),
            address=address,
            disc_size_bytes=self._source.sector_count * SECTOR_SIZE_BYTES,
        )

        # Read the extents. Embedded data is one of its own.
        extents: tuple[UdfExtent, ...] = (
            (UdfExtentEmbedded(data=fields.allocation_descriptors),)
            if fields.allocation_type == ALLOCATION_EMBEDDED
            else self._read_extents(
                descriptors=fields.allocation_descriptors,
                allocation_type=fields.allocation_type,
                partition=address.partition,
                descriptor_location=descriptor_location,
            )
        )

        # Check the extents hold the whole file.
        held_size_bytes = sum(extent.size_bytes for extent in extents)
        if held_size_bytes < fields.size_bytes:
            name = fields.identifier.name
            message = (
                f"the {name} in {descriptor_location} gives a size of "
                f"{fields.size_bytes} bytes (its extents hold only "
                f"{held_size_bytes} bytes)"
            )
            raise DiscFormatError(message)

        return UdfFileEntry(
            file_type=fields.file_type,
            size_bytes=fields.size_bytes,
            extents=extents,
        )

    def read_file_range(
        self,
        file_entry: UdfFileEntry,
        offset: int,
        size_bytes: int,
    ) -> bytes:
        """Return `size_bytes` of a file's data, from `offset` bytes into it.

        Args:
            file_entry: The file's File Entry.
            offset: Where the range starts, in bytes from the start of the file:
                0 or more.
            size_bytes: How many bytes to read: 0 or more, with the range all in
                the file.

        Raises:
            UnreadError: If a sector it needs wasn't read.
            DiscFormatError: If a block it needs can't be found.
            ValueError: If the range isn't all in the file, a caller's bug.
        """
        # Check the range is in the file. An empty one needs no extent.
        end = offset + size_bytes
        if offset < 0 or size_bytes < 0 or end > file_entry.size_bytes:
            message = (
                f"the range of {size_bytes} bytes at {offset} isn't all in the "
                f"file (it's {file_entry.size_bytes} bytes)"
            )
            raise ValueError(message)
        if size_bytes == 0:
            return b""

        # Read the part of each extent in the range, from the one holding its
        # start, stopping at the first after it.
        data = bytearray()
        first_index = file_entry.find_extent(offset)
        for index in range(first_index, len(file_entry.extents)):
            extent = file_entry.extents[index]
            extent_start = file_entry.extent_starts[index]
            if extent_start >= end:
                break
            data += self._read_extent(
                extent=extent,
                start=max(offset, extent_start) - extent_start,
                stop=min(end, extent_start + extent.size_bytes) - extent_start,
            )
        return bytes(data)

    def read_directory(
        self,
        directory: UdfFileEntry,
        path: str,
    ) -> UdfDirectory:
        """Return the files a directory lists, from its File Entry.

        An entry that can't be used is skipped, and one that isn't valid, with
        no valid copy in the mirror, ends the list; each is logged.

        Args:
            directory: The directory's File Entry.
            path: The directory's path, for messages.

        Raises:
            UnreadError: If a sector the directory's data needs wasn't read, the
                other copy's included where a FID isn't valid.
            DiscFormatError: If the data is too large, or a block it needs can't
                be found.
        """
        # Check the directory's data isn't too large to hold, then read it.
        if directory.size_bytes > DIRECTORY_MAX_SIZE_BYTES:
            # The path is from the disc, so `!a` escapes anything unsafe to
            # show.
            message = (
                f"the directory {path!a} is {directory.size_bytes} bytes "
                f"(at most {DIRECTORY_MAX_SIZE_BYTES} bytes allowed)"
            )
            raise DiscFormatError(message)
        directory_data = self.read_file_range(
            file_entry=directory,
            offset=0,
            size_bytes=directory.size_bytes,
        )

        # Parse its FIDs, using the mirror's copy of one that isn't valid or has
        # a bad CRC, where that copy is better. The mirror's copy of a block is
        # read only for such a FID, and kept for the next. Each pass after the
        # first continues the list after a FID taken from the mirror, so each
        # starts further on, and the loop ends.
        fids: list[FidFields] = []
        mirror_blocks: dict[UdfBlockAddress, bytes | UnreadError | None] = {}
        offset = 0
        while True:
            # Parse the FIDs from `offset`.
            fid_list = parse_fid_list(
                directory_data=directory_data,
                offset=offset,
                preceding_fid_count=len(fids),
            )
            for fields in fid_list.fids:
                # If the FID's CRC is bad and the mirror's copy is good, use
                # that.
                used_fields = self._use_mirror_if_bad_crc(
                    directory=directory,
                    directory_data=directory_data,
                    offset=offset,
                    fields=fields,
                    mirror_blocks=mirror_blocks,
                )
                fids.append(used_fields)

                # Step to the next FID, which starts right after this one.
                offset += fields.size_bytes

            # If the list ended at a FID that isn't valid, and the mirror's copy
            # is a FID, use that copy, and continue the list after it: its size
            # is the one to trust, as the first copy's may be wrong.
            end = fid_list.end
            if not isinstance(end, FidListInvalid):
                break
            mirror_fields = self._read_mirror_fid(
                directory=directory,
                directory_data=directory_data,
                offset=offset,
                expected_size_bytes=None,
                mirror_blocks=mirror_blocks,
            )
            if mirror_fields is None:
                break
            fids.append(mirror_fields)
            offset += mirror_fields.size_bytes

        # List the files the FIDs give.
        return parse_directory(
            fid_list=FidList(fids=tuple(fids), end=end),
            path=path,
            partitions=self.volume.partitions,
        )
