# SPDX-License-Identifier: GPL-3.0-or-later
"""The data in drives' answers to commands, read from untrusted bytes.

Each section reads the answer to one command in `commands`. Larger answers have
modules of their own: `inquiry` and `sense_data`.
"""

# Each section gives its answer's layout, and the draft and section it comes
# from.

from disc_badger.disc import SECTOR_SIZE_BYTES
from disc_badger.drive.commands import READ_CAPACITY_SIZE_BYTES

################################################################################
# READ CAPACITY
################################################################################

# The layout, from MMC-5 section 6.19.3, table 358::
#
#     bytes 0-3  Logical Block Address (the address of the disc's last sector)
#     bytes 4-7  Block Length in Bytes (the size of its sectors)
_LAST_LBA_BYTES = slice(0, 4)
_BLOCK_LENGTH_BYTES = slice(4, 8)


class CapacityDataError(ValueError):
    """READ CAPACITY data that can't be used; the message is the report.

    For example "READ CAPACITY data is 4 bytes (8 bytes required)".
    """


def parse_sector_count(data: bytes) -> int:
    """Return how many sectors READ CAPACITY data says the disc has.

    Args:
        data: The data the drive sent back.

    Raises:
        CapacityDataError: If the data is short, or its sectors aren't the 2,048
            bytes of a DVD or Blu-ray.
    """
    # Check there's enough to read.
    if len(data) < READ_CAPACITY_SIZE_BYTES:
        message = (
            f"READ CAPACITY data is {len(data)} bytes "
            f"({READ_CAPACITY_SIZE_BYTES} bytes required)"
        )
        raise CapacityDataError(message)

    # Check the sectors are the size every read assumes.
    block_length = int.from_bytes(data[_BLOCK_LENGTH_BYTES], byteorder="big")
    if block_length != SECTOR_SIZE_BYTES:
        message = (
            f"READ CAPACITY sector size is {block_length} bytes "
            f"({SECTOR_SIZE_BYTES} bytes required)"
        )
        raise CapacityDataError(message)

    # Count the sectors: the drive gives the last one's address, and the first
    # is at address 0.
    return int.from_bytes(data[_LAST_LBA_BYTES], byteorder="big") + 1
