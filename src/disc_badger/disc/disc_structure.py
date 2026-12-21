# SPDX-License-Identifier: GPL-3.0-or-later
"""`DiscStructure`: how one disc is organized, from its file system up."""

import logging

from disc_badger.disc import iso9660, udf
from disc_badger.disc.sector_source import SectorSource, UnreadError
from disc_badger.disc.udf import UdfVolume

_LOGGER = logging.getLogger(__name__)


class DiscStructure:
    """How one disc is organized: its file system and what it names.

    It's read through a sector source, from the disc in a drive or from a copy
    of it, such as a rip folder or an image, so it isn't the physical disc. Only
    the structures are read, never the video itself.

    Attributes:
        sector_count: How many sectors the disc has.
        udf_volume: What its UDF volume descriptors say.
        label: The disc's name, from its structures; None if none was found.
            None also covers an ISO 9660 sector that couldn't be read when UDF
            gave no name, which is logged. The name is optional, so it isn't
            worth raising for: code that needs a name uses its own fallback
            either way.
    """

    sector_count: int
    udf_volume: UdfVolume
    label: str | None

    def __init__(self, source: SectorSource) -> None:
        """Read the disc's structures from `source`.

        Args:
            source: Where to read the disc's sectors from.

        Raises:
            UnreadError: If a sector the structures need can't be supplied.
            DiscFormatError: If the structures aren't valid.
        """
        self.sector_count = source.sector_count
        self.udf_volume = udf.read_volume(source)
        self.label = self._read_label(source)

    def _read_label(self, source: SectorSource) -> str | None:
        """Return the first name the structures give the disc, if any.

        If UDF gives no name and the ISO 9660 sector that would hold one can't
        be read, that's logged, and the disc has no name.

        Args:
            source: Where to read the disc's sectors from.

        Returns:
            The name, or None if the structures give none.
        """
        # Try the names UDF gives, the logical volume's first.
        for name in (
            self.udf_volume.logical_volume_identifier,
            self.udf_volume.volume_identifier,
        ):
            if name.strip(" "):
                return name.strip(" ")

        # UDF gives no name: try ISO 9660's. If its sector can't be read, log
        # rather than raise, as the name is optional.
        try:
            return iso9660.read_volume_identifier(source)
        except UnreadError as error:
            _LOGGER.warning("%s, so the disc's name may be missing", error)
            return None
