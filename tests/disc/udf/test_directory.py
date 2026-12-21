# SPDX-License-Identifier: GPL-3.0-or-later

import re

import pytest

from disc_badger.disc import DiscFormatError
from disc_badger.disc.udf.descriptor_tag import TagIdentifier
from disc_badger.disc.udf.directory import (
    FidFields,
    UdfDirectoryEntry,
    parse_directory_entry,
    parse_fid,
)
from disc_badger.disc.udf.partition import UdfBlockAddress
from tests.fakes import (
    COMPRESSION_ID_16_BITS,
    DELETED_CHARACTERISTIC,
    DIRECTORY_CHARACTERISTIC,
    EXISTENCE_CHARACTERISTIC,
    METADATA_CHARACTERISTIC,
    PARENT_CHARACTERISTIC,
    PARTITION,
    compressed_unicode,
    descriptor,
    file_identifier_descriptor,
    long_ad,
    with_bad_checksum,
    with_bad_crc,
)

# Where the File Entry of each entry the tests parse is.
ENTRY_BLOCK = 10
ENTRY_ICB = long_ad(ENTRY_BLOCK, size_bytes=2048)
ENTRY_ADDRESS = UdfBlockAddress(partition=PARTITION, block=ENTRY_BLOCK)
NAME = "VIDEO_TS"


def make_fid_fields(
    file_identifier: bytes = compressed_unicode(NAME),
    icb: bytes = ENTRY_ICB,
    characteristics: int = 0,
) -> FidFields:
    """Return the fields of a FID with a good CRC.

    Args:
        file_identifier: Its File Identifier: the file's name, in OSTA
            Compressed Unicode.
        icb: Its ICB: a long_ad, giving where the file's File Entry is.
        characteristics: Its File Characteristics.
    """
    return FidFields(
        bad_crc=False,
        characteristics=characteristics,
        icb=icb,
        file_identifier=file_identifier,
        size_bytes=48,
    )


################################################################################
# FIDs
################################################################################


def test_parse_fid_reads_its_fields() -> None:
    # 38 bytes, 32 of Implementation Use, and a 9-byte name, padded to 80.
    fid = file_identifier_descriptor(
        compressed_unicode(NAME),
        ENTRY_ICB,
        characteristics=DIRECTORY_CHARACTERISTIC,
        implementation_use=bytes(32),
    )
    fields = parse_fid(bytes(8) + fid + bytes(8), offset=8)
    assert fields == FidFields(
        bad_crc=False,
        characteristics=DIRECTORY_CHARACTERISTIC,
        icb=ENTRY_ICB,
        file_identifier=b"\x08VIDEO_TS",
        size_bytes=80,
    )


def test_parse_fid_doesnt_check_its_location() -> None:
    fid = file_identifier_descriptor(
        compressed_unicode(NAME),
        ENTRY_ICB,
        tag_location=12345,
    )
    assert parse_fid(fid, offset=0).file_identifier == b"\x08VIDEO_TS"


def test_parse_fid_reports_a_bad_crc() -> None:
    fid = file_identifier_descriptor(compressed_unicode(NAME), ENTRY_ICB)
    assert parse_fid(with_bad_crc(fid), offset=0).bad_crc


@pytest.mark.parametrize(
    ("directory_data", "message"),
    [
        (
            file_identifier_descriptor(compressed_unicode(NAME), ENTRY_ICB)[
                :-1
            ],
            (
                "the FILE_IDENTIFIER_DESCRIPTOR at byte 0 runs past the "
                "directory's data"
            ),
        ),
        (
            with_bad_checksum(
                file_identifier_descriptor(compressed_unicode(NAME), ENTRY_ICB),
            ),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 0",
        ),
        (
            descriptor(TagIdentifier.FILE_ENTRY, 0, bytes(24)),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 0",
        ),
        (bytes(40), "no FILE_IDENTIFIER_DESCRIPTOR at byte 0"),
        (
            # A 40-byte FID whose CRC covers 4 bytes after it.
            descriptor(
                TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR,
                0,
                file_identifier_descriptor(
                    compressed_unicode("A"),
                    ENTRY_ICB,
                )[16:]
                + b"NEXT",
            ),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 0",
        ),
    ],
    ids=[
        "past the data",
        "bad checksum",
        "another descriptor",
        "zeros",
        "crc past the fid",
    ],
)
def test_parse_fid_refuses_an_invalid_one(
    directory_data: bytes,
    message: str,
) -> None:
    with pytest.raises(DiscFormatError, match=f"^{re.escape(message)}$"):
        # It raises, so there is no result to use.
        _ = parse_fid(directory_data, offset=0)


################################################################################
# Directory entries
################################################################################


@pytest.mark.parametrize(
    "characteristics",
    [0, EXISTENCE_CHARACTERISTIC, DIRECTORY_CHARACTERISTIC],
    ids=["file", "hidden", "directory"],
)
def test_parse_directory_entry_lists_a_file(characteristics: int) -> None:
    fields = make_fid_fields(characteristics=characteristics)
    assert parse_directory_entry(fields, (PARTITION,)) == UdfDirectoryEntry(
        name=NAME,
        address=ENTRY_ADDRESS,
    )


@pytest.mark.parametrize(
    "characteristics",
    [
        DELETED_CHARACTERISTIC,
        PARENT_CHARACTERISTIC | DIRECTORY_CHARACTERISTIC,
        METADATA_CHARACTERISTIC,
    ],
    ids=["deleted", "parent", "metadata"],
)
def test_parse_directory_entry_skips_one_that_gives_no_file(
    characteristics: int,
) -> None:
    fields = make_fid_fields(characteristics=characteristics)
    assert parse_directory_entry(fields, (PARTITION,)) is None


@pytest.mark.parametrize(
    ("file_identifier", "name"),
    [
        (
            compressed_unicode("Ünïcode 映画", COMPRESSION_ID_16_BITS),
            "Ünïcode 映画",
        ),
        # An odd byte at the end of 16-bit text has no pair, so is left out.
        (b"\x10\x00A\x00", "A"),
    ],
    ids=["16-bit", "odd byte"],
)
def test_parse_directory_entry_decodes_its_name(
    file_identifier: bytes,
    name: str,
) -> None:
    fields = make_fid_fields(file_identifier=file_identifier)
    entry = parse_directory_entry(fields, (PARTITION,))
    assert entry is not None
    assert entry.name == name


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            make_fid_fields(file_identifier=b"\x07AB"),
            "Compression ID 7 is neither 8 nor 16",
        ),
        (make_fid_fields(file_identifier=b""), "the name is empty"),
        (make_fid_fields(file_identifier=b"\x08"), "the name is empty"),
        (
            make_fid_fields(file_identifier=compressed_unicode(".")),
            "the name '.' is reserved for paths",
        ),
        (
            make_fid_fields(file_identifier=compressed_unicode("..")),
            "the name '..' is reserved for paths",
        ),
        (
            make_fid_fields(file_identifier=compressed_unicode("A/B")),
            "the name 'A/B' holds '/'",
        ),
        (
            make_fid_fields(file_identifier=compressed_unicode("A\\B")),
            r"the name 'A\\B' holds '\\'",
        ),
        (
            make_fid_fields(file_identifier=compressed_unicode("A\0B")),
            r"the name 'A\x00B' holds '\x00'",
        ),
        (
            make_fid_fields(
                icb=long_ad(ENTRY_BLOCK, 2048, partition_reference=5)
            ),
            "partition reference 5 has no partition map",
        ),
    ],
    ids=[
        "unknown compression",
        "no bytes",
        "no characters",
        "dot",
        "dot dot",
        "slash",
        "backslash",
        "nul",
        "no partition",
    ],
)
def test_parse_directory_entry_refuses_one_it_cant_use(
    fields: FidFields,
    message: str,
) -> None:
    with pytest.raises(DiscFormatError, match=f"^{re.escape(message)}$"):
        # It raises, so there is no result to use.
        _ = parse_directory_entry(fields, (PARTITION,))
