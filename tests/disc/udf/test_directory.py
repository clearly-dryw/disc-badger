# SPDX-License-Identifier: GPL-3.0-or-later

import logging
import re

import pytest

from disc_badger.disc import DiscFormatError
from disc_badger.disc.udf.descriptor_tag import TagIdentifier
from disc_badger.disc.udf.directory import (
    FidFields,
    UdfDirectory,
    parse_directory,
    parse_directory_entry,
    parse_fid,
    parse_fid_list,
)
from tests.fakes import (
    COMPRESSION_ID_16_BITS,
    DELETED_CHARACTERISTIC,
    DIRECTORY_CHARACTERISTIC,
    DIRECTORY_PATH,
    EXISTENCE_CHARACTERISTIC,
    LISTED_FILE_BLOCK,
    METADATA_CHARACTERISTIC,
    PARENT_CHARACTERISTIC,
    PARTITION,
    ROOT_BLOCK,
    encode_compressed_unicode,
    make_descriptor,
    make_directory_entry,
    make_fid,
    make_file_identifier_descriptor,
    make_long_ad,
    with_bad_checksum,
    with_bad_crc,
)

# The ICB of the file a FID lists, as `make_fid` records it.
LISTED_FILE_ICB = make_long_ad(block=LISTED_FILE_BLOCK, size_bytes=2048)
NAME = "VIDEO_TS"


def make_fid_fields(
    file_identifier: bytes = encode_compressed_unicode(NAME),
    icb: bytes = LISTED_FILE_ICB,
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
    fid_data = make_fid(
        name=NAME,
        characteristics=DIRECTORY_CHARACTERISTIC,
        implementation_use=bytes(32),
    )
    fields = parse_fid(directory_data=bytes(8) + fid_data + bytes(8), offset=8)
    assert fields == FidFields(
        bad_crc=False,
        characteristics=DIRECTORY_CHARACTERISTIC,
        icb=LISTED_FILE_ICB,
        file_identifier=b"\x08VIDEO_TS",
        size_bytes=80,
    )


def test_parse_fid_doesnt_check_its_location() -> None:
    fid_data = make_file_identifier_descriptor(
        file_identifier=encode_compressed_unicode(NAME),
        icb=LISTED_FILE_ICB,
        tag_location=12345,
    )
    assert (
        parse_fid(directory_data=fid_data, offset=0).file_identifier
        == b"\x08VIDEO_TS"
    )


def test_parse_fid_reports_a_bad_crc() -> None:
    fid_data = make_fid(NAME)
    assert parse_fid(directory_data=with_bad_crc(fid_data), offset=0).bad_crc


@pytest.mark.parametrize(
    ("directory_data", "message"),
    [
        (
            make_fid(NAME)[:-1],
            (
                "the FILE_IDENTIFIER_DESCRIPTOR at byte 0 runs past the "
                "directory's data"
            ),
        ),
        (
            with_bad_checksum(make_fid(NAME)),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 0",
        ),
        (
            make_descriptor(
                identifier=TagIdentifier.FILE_ENTRY,
                tag_location=0,
                body=bytes(24),
            ),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 0",
        ),
        (bytes(40), "no FILE_IDENTIFIER_DESCRIPTOR at byte 0"),
        (
            # A 40-byte FID whose CRC covers 4 bytes after it.
            make_descriptor(
                identifier=TagIdentifier.FILE_IDENTIFIER_DESCRIPTOR,
                tag_location=0,
                body=make_fid("A")[16:] + b"NEXT",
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
        _ = parse_fid(directory_data=directory_data, offset=0)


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
    assert parse_directory_entry(
        fields=fields,
        partitions=(PARTITION,),
    ) == make_directory_entry(
        name=NAME,
        block=LISTED_FILE_BLOCK,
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
    assert parse_directory_entry(fields=fields, partitions=(PARTITION,)) is None


@pytest.mark.parametrize(
    ("file_identifier", "name"),
    [
        (
            encode_compressed_unicode(
                text="Ünïcode 映画",
                compression_id=COMPRESSION_ID_16_BITS,
            ),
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
    entry = parse_directory_entry(fields=fields, partitions=(PARTITION,))
    assert entry is not None
    assert entry.name == name


@pytest.mark.parametrize(
    ("fields", "message"),
    [
        (
            make_fid_fields(file_identifier=b"\x07AB"),
            "Compression ID is 7 (8 or 16 required)",
        ),
        (make_fid_fields(file_identifier=b""), "the name is empty"),
        (make_fid_fields(file_identifier=b"\x08"), "the name is empty"),
        (
            make_fid_fields(file_identifier=encode_compressed_unicode(".")),
            "the name '.' is reserved for paths",
        ),
        (
            make_fid_fields(file_identifier=encode_compressed_unicode("..")),
            "the name '..' is reserved for paths",
        ),
        (
            make_fid_fields(file_identifier=encode_compressed_unicode("A/B")),
            "the name 'A/B' holds '/'",
        ),
        (
            make_fid_fields(file_identifier=encode_compressed_unicode("A\\B")),
            r"the name 'A\\B' holds '\\'",
        ),
        (
            make_fid_fields(file_identifier=encode_compressed_unicode("A\0B")),
            r"the name 'A\x00B' holds '\x00'",
        ),
        (
            make_fid_fields(
                icb=make_long_ad(
                    block=LISTED_FILE_BLOCK,
                    size_bytes=2048,
                    partition_reference=5,
                ),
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
        _ = parse_directory_entry(fields=fields, partitions=(PARTITION,))


################################################################################
# Directories
################################################################################

# The FID for the parent directory, which has no name.
PARENT_FID = make_file_identifier_descriptor(
    file_identifier=b"",
    icb=make_long_ad(block=ROOT_BLOCK, size_bytes=2048),
    characteristics=PARENT_CHARACTERISTIC | DIRECTORY_CHARACTERISTIC,
)


def parse_directory_data(directory_data: bytes) -> UdfDirectory:
    """Return the directory `directory_data` records, its FIDs from the start.

    Args:
        directory_data: The directory's data.
    """
    fid_list = parse_fid_list(
        directory_data=directory_data,
        offset=0,
        preceding_fid_count=0,
    )
    return parse_directory(
        fid_list=fid_list,
        path=DIRECTORY_PATH,
        partitions=(PARTITION,),
    )


def test_parse_directory_lists_its_entries_in_order() -> None:
    directory = parse_directory_data(
        PARENT_FID
        + make_fid(
            name="VIDEO_TS",
            block=11,
            characteristics=DIRECTORY_CHARACTERISTIC,
        )
        + make_fid(
            name="AUDIO_TS",
            block=12,
            characteristics=DIRECTORY_CHARACTERISTIC,
        ),
    )
    assert directory == UdfDirectory(
        entries=(
            make_directory_entry(name="VIDEO_TS", block=11),
            make_directory_entry(name="AUDIO_TS", block=12),
        ),
        partly_parsed=False,
    )


@pytest.mark.parametrize(
    "directory_data",
    [b"", PARENT_FID],
    ids=["no data", "parent only"],
)
def test_parse_directory_reads_an_empty_directory(
    directory_data: bytes,
) -> None:
    assert parse_directory_data(directory_data) == UdfDirectory(
        entries=(),
        partly_parsed=False,
    )


def test_parse_directory_ignores_too_few_bytes_for_a_fid(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # 37 bytes can't hold the fields every FID has.
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(
            make_fid(name="VIDEO_TS", block=11) + bytes(37),
        )
    assert directory == UdfDirectory(
        entries=(make_directory_entry(name="VIDEO_TS", block=11),),
        partly_parsed=False,
    )
    assert not caplog.messages


@pytest.mark.parametrize(
    ("invalid", "reason"),
    [
        (
            with_bad_checksum(make_fid("D")),
            "no FILE_IDENTIFIER_DESCRIPTOR at byte 120",
        ),
        (
            # Its Implementation Use is longer than the rest of the data.
            make_fid(name="D", implementation_use=bytes(1000))[:40],
            (
                "the FILE_IDENTIFIER_DESCRIPTOR at byte 120 runs past the "
                "directory's data"
            ),
        ),
    ],
    ids=["bad tag", "past the data"],
)
def test_parse_directory_ends_at_an_invalid_fid(
    invalid: bytes,
    reason: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Three FIDs of 40 bytes, then one that isn't valid: the rest can't be
    # found, so the FID after it gives no entry.
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(
            make_fid(name="A", block=11)
            + make_fid(name="B", block=12)
            + make_fid(name="C", block=13)
            + invalid
            + make_fid(name="E", block=14),
        )
    assert directory == UdfDirectory(
        entries=(
            make_directory_entry(name="A", block=11),
            make_directory_entry(name="B", block=12),
            make_directory_entry(name="C", block=13),
        ),
        partly_parsed=True,
    )
    assert caplog.messages == [
        f"UDF directory '/DIR' is invalid from FID 4 ({reason})",
    ]


def test_parse_directory_skips_fids_it_cant_use(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The parent, deleted, and metadata FIDs give no file, so aren't logged.
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(
            PARENT_FID
            + make_fid(name="DELETED", characteristics=DELETED_CHARACTERISTIC)
            + make_fid(name="STREAM", characteristics=METADATA_CHARACTERISTIC)
            + make_file_identifier_descriptor(
                file_identifier=b"\x07AB",
                icb=LISTED_FILE_ICB,
            )
            + make_fid("A/B")
            + make_fid(name="KEPT", block=11),
        )
    assert directory == UdfDirectory(
        entries=(make_directory_entry(name="KEPT", block=11),),
        partly_parsed=False,
    )
    assert caplog.messages == [
        (
            "FID 4 of UDF directory '/DIR' skipped (Compression ID is 7 "
            "(8 or 16 required))"
        ),
        "FID 5 of UDF directory '/DIR' skipped (the name 'A/B' holds '/')",
    ]


def test_parse_directory_keeps_the_first_of_names_alike_ignoring_case(
    caplog: pytest.LogCaptureFixture,
) -> None:
    # Case folding makes "STRASSE" and the same word with an Eszett alike, as
    # lower case wouldn't.
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(
            make_fid(name="VIDEO_TS", block=11)
            + make_fid(name="video_ts", block=12)
            + make_fid(name="STRASSE", block=13)
            + make_fid(name="straße", block=14),
        )
    assert directory.entries == (
        make_directory_entry(name="VIDEO_TS", block=11),
        make_directory_entry(name="STRASSE", block=13),
    )
    assert caplog.messages == [
        (
            "FID 2 of UDF directory '/DIR' skipped ('video_ts' is listed "
            "already, ignoring case)"
        ),
        (
            "FID 4 of UDF directory '/DIR' skipped ('stra\\xdfe' is listed "
            "already, ignoring case)"
        ),
    ]


def test_parse_directory_lists_a_name_a_deleted_fid_had(
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(
            make_fid(
                name="VIDEO_TS",
                block=11,
                characteristics=DELETED_CHARACTERISTIC,
            )
            + make_fid(name="video_ts", block=12),
        )
    assert directory.entries == (
        make_directory_entry(name="video_ts", block=12),
    )
    assert not caplog.messages


def test_parse_directory_reads_fids_up_to_its_limit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    monkeypatch.setattr(
        "disc_badger.disc.udf.directory._DIRECTORY_MAX_FIDS",
        2,
    )
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(make_fid("A") + make_fid("B"))
    assert [file.name for file in directory.entries] == ["A", "B"]
    assert not caplog.messages


def test_parse_directory_ignores_the_fids_past_its_limit(
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    # The parent's FID counts toward the limit, though it gives no entry. The
    # FID after the second isn't valid, but isn't parsed, so the list isn't
    # partly parsed.
    monkeypatch.setattr(
        "disc_badger.disc.udf.directory._DIRECTORY_MAX_FIDS",
        2,
    )
    with caplog.at_level(logging.WARNING):
        directory = parse_directory_data(PARENT_FID + make_fid("A") + bytes(40))
    assert directory == UdfDirectory(
        entries=(make_directory_entry(name="A", block=LISTED_FILE_BLOCK),),
        partly_parsed=False,
    )
    assert caplog.messages == [
        (
            "only the first 2 FIDs of UDF directory '/DIR' are used "
            "(it holds more)"
        ),
    ]
