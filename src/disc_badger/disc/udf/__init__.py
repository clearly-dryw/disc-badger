# SPDX-License-Identifier: GPL-3.0-or-later
"""The UDF file system's volume, read from untrusted sectors.

`read_volume` finds the volume through its anchor and reads the descriptors that
describe it, using another copy of each where one can't be used. A
`UdfFileSystem` reads the volume too, then the files in it: each File Entry, and
each directory and file's data, when asked for.
"""

# DVDs and Blu-rays keep their files in UDF, the Universal Disk Format. Its
# structures are defined in ECMA-167, and the UDF specification narrows them
# down. Every integer in them is little-endian.
#
# The standards' terms this package uses:
#
# - Descriptor: a record on the disc describing part of the file system, such as
#   where the volume's parts are, what the volume is called, or where a file's
#   data is. Following descriptors from one to the next is how a reader finds
#   the files. Each is usually one sector long, and starts with a tag saying
#   what kind it is, which also lets a reader check it was recorded correctly.
# - Extent: a run of consecutive sectors, given by the LBA of its first sector,
#   or by its first block in a partition, and how many bytes it holds. It's how
#   a descriptor says where something else is, such as a sequence of descriptors
#   or a piece of a file's data.
# - Anchor: the Anchor Volume Descriptor Pointer, a descriptor at a fixed LBA,
#   so a reader can find it knowing nothing else about the disc. A disc records
#   it in two or more set places, near its start and its end, every copy
#   pointing to the same sequences, so one copy that's unread or invalid doesn't
#   hide the volume.
# - Volume Descriptor Sequence: a run of descriptors that together describe the
#   volume. A disc usually records it twice: the main sequence, and a backup in
#   other sectors, the reserve. It's recorded in one extent, or in several
#   linked by Volume Descriptor Pointers; the anchor gives the first extent of
#   each sequence. A descriptor may appear in a sequence more than once, as a
#   disc that's written to again records newer versions. The version with the
#   highest sequence number prevails: it's the newest, and the one a reader
#   uses. "Prevailing" is ECMA-167's word for it, so the code uses it too.
# - Logical Volume Descriptor: the descriptor of the volume the files are in. It
#   gives the volume's name, the size of its blocks, and a partition map naming
#   each partition the volume uses.
# - Partition: a run of sectors holding files.
# - Block: a partition's unit of space, one sector on every disc this reader
#   supports. A partition numbers its blocks from 0.
# - Partition Descriptor: the descriptor saying where on the disc a partition
#   is.
# - Partition reference: a partition's index in the Logical Volume Descriptor's
#   partition maps, which is how a file's location names its partition.
# - Metadata partition: a partition whose blocks are those of a file, the
#   metadata file, held in another partition. UDF 2.50 and later keep file
#   entries and directories there, and a mirror file can keep a second copy.
# - Primary Volume Descriptor: the descriptor of the disc as a whole, which
#   gives it a name too.
# - File Set Descriptor: the descriptor saying where the root directory is.
# - File Entry: the descriptor of one file, a directory included: what kind of
#   file it is, its size, and where its data is. An Extended File Entry is a
#   longer form of it, read the same way.
# - Allocation descriptor: one extent in a File Entry's list of where its data
#   is. A list too long for the File Entry's block continues in an Allocation
#   Extent Descriptor. ECMA-167 calls its two forms short_ad and long_ad: a
#   short_ad's extent is in the partition of the list holding it, and a long_ad
#   names its partition.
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
