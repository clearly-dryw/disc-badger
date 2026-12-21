# SPDX-License-Identifier: GPL-3.0-or-later
"""A synthetic ISO 9660 Primary Volume Descriptor, for `SectorSourceFake`."""

# The layout is in `disc_badger.disc.iso9660`. Offsets and values are restated
# here on purpose, rather than imported, so a wrong one in the reader is caught.

ISO9660_PRIMARY_LBA = 16


def make_iso9660_primary_volume_descriptor(volume_identifier: str) -> bytes:
    """Return an ISO 9660 Primary Volume Descriptor with this volume name.

    Args:
        volume_identifier: The volume's name, in ASCII, at most 32 characters.
    """
    name = volume_identifier.encode("ascii").ljust(32, b" ")
    return b"\x01CD001\x01\x00" + bytes(32) + name
