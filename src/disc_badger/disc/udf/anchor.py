# SPDX-License-Identifier: GPL-3.0-or-later
"""The anchor, which says where the Volume Descriptor Sequences are."""

from disc_badger.disc.disc_format_error import DiscFormatError
from disc_badger.disc.sector_source import (
    SectorSource,
    UnreadError,
)
from disc_badger.disc.udf.descriptor_tag import (
    TagIdentifier,
    log_bad_crc,
    parse_tag,
)
from disc_badger.disc.udf.extent import Extent, parse_extent

# The Anchor Volume Descriptor Pointer, from ECMA-167 part 3 section 10.2,
# figure 8::
#
#     bytes 0-15    Descriptor Tag
#     bytes 16-23   Main Volume Descriptor Sequence Extent
#     bytes 24-31   Reserve Volume Descriptor Sequence Extent (length 0: none)
#     bytes 32-511  Reserved
_MAIN_EXTENT_OFFSET = 16
_RESERVE_EXTENT_OFFSET = 24

# Where the anchor's copies are, in the order they're tried. UDF 2.60 section
# 2.2.3 records it in at least two of:
#
# - sector 256;
# - the last sector;
# - 256 sectors before the last.
#
# A disc whose writing wasn't finished may have only one, at sector 256 or 512.
_ANCHOR_FIRST_LBA = 256
_ANCHOR_BEFORE_LAST_SECTORS = 256
_ANCHOR_UNFINISHED_LBA = 512


def _list_anchor_lbas(sector_count: int) -> list[int]:
    """Return where the anchor's copies may be, once each, in order to try.

    Args:
        sector_count: How many sectors the disc has.
    """
    last_lba = sector_count - 1
    lbas = [
        _ANCHOR_FIRST_LBA,
        last_lba,
        last_lba - _ANCHOR_BEFORE_LAST_SECTORS,
        _ANCHOR_UNFINISHED_LBA,
    ]
    # On a tiny disc some of these are the same sector, or before the first.
    return list(dict.fromkeys(lba for lba in lbas if lba >= 0))


def _parse_anchor(anchor: bytes) -> list[Extent]:
    """Return the first extent of each sequence an anchor gives.

    Args:
        anchor: The anchor's sector.
    """
    main = parse_extent(descriptor_bytes=anchor, offset=_MAIN_EXTENT_OFFSET)
    reserve = parse_extent(
        descriptor_bytes=anchor,
        offset=_RESERVE_EXTENT_OFFSET,
    )
    return [main, reserve] if reserve.size_bytes else [main]


def read_anchor(source: SectorSource) -> list[Extent]:
    """Return where the anchor says the Volume Descriptor Sequences start.

    They come from the first copy of the anchor with a good CRC, or from the
    first with a bad one if none is good.

    Args:
        source: The disc's sectors.

    Returns:
        The main sequence's first extent, then the reserve's if one is recorded.

    Raises:
        DiscFormatError: If no copy is an anchor.
        UnreadError: If no copy could be read at all. It names the first copy's
            sector.
    """
    # Try each anchor copy in turn, remembering those with a bad CRC, and
    # whether any could be read.
    anchor_lbas = _list_anchor_lbas(source.sector_count)
    bad_crc_anchors: list[tuple[int, bytes]] = []
    any_read = False
    for lba in anchor_lbas:
        # Read the copy. If it can't be read, skip it.
        try:
            anchor_sector = source.read(lba=lba, count=1)
        except UnreadError:
            continue
        any_read = True

        # Skip a sector that isn't an anchor: one with no valid tag, or a tag of
        # another kind.
        anchor_tag = parse_tag(descriptor_bytes=anchor_sector, tag_location=lba)
        if anchor_tag is None or (
            anchor_tag.identifier
            != TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER
        ):
            continue

        # Skip a copy with a bad CRC: every copy is the same, so another may be
        # good. Retain it to fall back on if none is.
        if anchor_tag.bad_crc:
            bad_crc_anchors.append((lba, anchor_sector))
            continue

        # Every check passed: use this copy.
        return _parse_anchor(anchor_sector)

    # No copy is good. If none could be read, or none is an anchor, raise.
    if not any_read:
        raise UnreadError(_ANCHOR_FIRST_LBA)
    if not bad_crc_anchors:
        sectors = ", ".join(str(lba) for lba in anchor_lbas)
        name = TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER.name
        raise DiscFormatError(f"no UDF {name} in sectors {sectors}")

    # Every copy read has a bad CRC: use the first, logging it, rather than lose
    # the volume.
    lba, anchor_sector = bad_crc_anchors[0]
    log_bad_crc(
        identifier=TagIdentifier.ANCHOR_VOLUME_DESCRIPTOR_POINTER,
        descriptor_location=f"sector {lba}",
    )
    return _parse_anchor(anchor_sector)
