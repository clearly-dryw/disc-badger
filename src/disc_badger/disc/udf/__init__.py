# SPDX-License-Identifier: GPL-3.0-or-later
"""The UDF file system's volume, read from untrusted sectors.

`read_volume` finds the volume through its anchor and reads the descriptors that
describe it, using another copy of each where one can't be used. A
`UdfFileSystem` reads the volume too, then the files in it: each File Entry, and
each directory and file's data, when asked for.
"""

# DVDs and Blu-rays keep their files in UDF. Its structures are defined in
# ECMA-167, and the UDF specification narrows them down.
#
# The standards' terms this package uses:
#
# - Descriptor: a record on the disc describing part of the file system, such as
#   where the volume's parts are, what the volume is called, or where a file's
#   data is. Following descriptors from one to the next is how a reader finds
#   the files. Each is usually one sector long.
# - CRC (cyclic redundancy check): a number computed from a run of bytes and
#   recorded beside them, so a reader can check they're unchanged. A descriptor
#   whose bytes don't give its recorded CRC has a bad CRC.
# - Tag: the start of every descriptor, saying what kind it is, with a checksum
#   of the tag itself and the CRC of the rest of the descriptor, so a reader can
#   check the descriptor was recorded correctly.
# - Partition: a space where a volume keeps files.
# - Block: a partition's unit of space, one sector on every disc this reader
#   supports. A partition numbers its blocks from 0.
# - Physical partition: a partition that's a run of the disc's sectors, its
#   first block the first of them.
# - Extent: a run of consecutive sectors, or of a partition's consecutive
#   blocks, given by where it starts, as an LBA or a block, and how many bytes
#   it holds. It's how a descriptor says where something else is, such as a run
#   of descriptors or a piece of a file's data.
# - Volume Descriptor Sequence: a run of descriptors that together describe the
#   volume. A disc usually records it twice. It's recorded in one extent, or in
#   several linked by descriptors pointing onward. A descriptor may appear in a
#   sequence more than once, as a disc that's written to again records newer
#   versions.
# - Main sequence: the copy of the Volume Descriptor Sequence a reader uses
#   first.
# - Reserve: the other copy, in other sectors.
# - Volume Descriptor Pointer: a descriptor in a Volume Descriptor Sequence
#   giving the extent where the sequence continues.
# - Prevailing: of a descriptor's versions in a sequence, the one with the
#   highest sequence number: the newest, and the one a reader uses. It's
#   ECMA-167's word, so the code uses it too.
# - Anchor: the Anchor Volume Descriptor Pointer, a descriptor at a fixed LBA,
#   so a reader can find it knowing nothing else about the disc. A disc records
#   it in two or more set places, near its start and its end, every copy giving
#   the extents of the main sequence and the reserve, so one copy that's unread
#   or invalid doesn't hide the volume.
# - Partition map: a record naming one partition a volume uses.
# - Logical Volume Descriptor: the descriptor of the volume the files are in. It
#   gives the volume's name, the size of its blocks, and its partition maps.
# - Partition Descriptor: the descriptor saying where on the disc a physical
#   partition is.
# - Partition reference: a partition's index in the Logical Volume Descriptor's
#   partition maps, which is how a file's location names its partition.
# - Metadata file: a file in a physical partition whose blocks UDF 2.50 and
#   later use as a partition of their own.
# - Metadata partition: the partition made of the metadata file's blocks, where
#   UDF 2.50 and later keep the descriptors of files and directories.
# - Mirror file: a second file mapping the metadata partition's blocks, which
#   can keep a copy of them in other sectors.
# - Primary Volume Descriptor: the descriptor of the disc as a whole, which
#   gives the disc a name too.
# - File Set Descriptor: the descriptor saying where the root directory is.
# - File Entry: the descriptor of one file, a directory included: what kind of
#   file it is, its size, and where its data is.
# - Extended File Entry: a longer form of a File Entry, read the same way.
# - Allocation descriptor: one extent in a File Entry's list of where its data
#   is, in one of two forms.
# - Allocation Extent Descriptor: a descriptor continuing a list of allocation
#   descriptors too long for its File Entry's block.
# - short_ad (Short Allocation Descriptor): an allocation descriptor whose
#   extent is in the partition of the list holding it.
# - long_ad (Long Allocation Descriptor): an allocation descriptor that names
#   its extent's partition.
# - FID (File Identifier Descriptor): one entry of a directory: a file's name,
#   and where its File Entry is. A directory's data is a list of them.
#
# How the volume is read: the anchor gives the extents of the main sequence and
# of the reserve. Walking a sequence finds its descriptors, and the volume is
# read from those: from the main sequence's, or the reserve's if the main one
# can't be used whole. A copy of the anchor or a sequence with a bad CRC is
# passed over for one without, and used only if there's none.
#
# How files are found: the Logical Volume Descriptor says where the File Set
# Descriptor is, which says where the root directory's File Entry is. A File
# Entry's allocation descriptors give its data's extents, each in a partition.
# In a physical partition, block b is the sector b sectors into it. In a
# metadata partition, block b is the b-th block of the metadata file, found
# through that file's File Entry, or through its mirror's where the metadata
# file can't be read. A directory's FIDs give the files in it, each with the
# block of its File Entry.
#
# A disc may have been made wrongly, or a copy of one crafted, so every
# descriptor's tag is checked before the descriptor is used, every offset is
# checked against the data read, and every loop is bounded.

from disc_badger.disc.udf.directory import UdfDirectoryEntry
from disc_badger.disc.udf.file_entry import FileType, UdfFileEntry
from disc_badger.disc.udf.file_system import UdfFileSystem
from disc_badger.disc.udf.partition import (
    UdfBlockAddress,
    UdfPartitionMetadata,
    UdfPartitionPhysical,
)
from disc_badger.disc.udf.volume import UdfVolume, read_volume

__all__ = [
    "FileType",
    "UdfBlockAddress",
    "UdfDirectoryEntry",
    "UdfFileEntry",
    "UdfFileSystem",
    "UdfPartitionMetadata",
    "UdfPartitionPhysical",
    "UdfVolume",
    "read_volume",
]
