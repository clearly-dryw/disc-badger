# SPDX-License-Identifier: GPL-3.0-or-later

import hashlib

import pytest

from disc_badger.drive.inquiry import (
    InquiryData,
    InquiryDataError,
    PeripheralDeviceType,
    PeripheralQualifier,
)
from tests.fakes import INQUIRY_DATA_OPTICAL_DRIVE

# What a drive sends when asked for 96 bytes: its 36 bytes of standard data,
# then zeros.
INQUIRY_SIZE_BYTES = 96
PADDED = INQUIRY_DATA_OPTICAL_DRIVE.ljust(INQUIRY_SIZE_BYTES, b"\0")

# Values the standard's tables don't list: a reserved device type and a reserved
# qualifier.
DEVICE_TYPE_NOT_LISTED = 0x13
QUALIFIER_NOT_LISTED = 0b010

# INQUIRY data comes from the device, so the parser must cope with any bytes at
# all, raising only InquiryDataError. The answers are pseudo-random, from
# SHAKE-256: every run checks the same ones, so a failure can be reproduced.
FUZZ_CASES = 3000
MAX_FUZZ_SIZE_BYTES = 300  # more than the 255 Disc Badger can ask for
QUALIFIER_COUNT = 8  # three bits
DEVICE_TYPE_COUNT = 32  # five bits
# SPC-3's layout, written out rather than read from the module, so a wrong value
# can't pass unnoticed: at least 36 bytes, and byte 4 giving how many follow it.
MIN_SIZE_BYTES = 36
LENGTH_BYTE = 4
HEADER_SIZE_BYTES = 5


def _with_first_byte(first_byte: int) -> InquiryData:
    """Return the optical drive's INQUIRY data with another byte 0.

    Args:
        first_byte: The byte 0 to use instead.
    """
    return InquiryData.parse(bytes([first_byte]) + PADDED[1:])


def test_an_optical_drive_is_read() -> None:
    inquiry = InquiryData.parse(PADDED)
    assert inquiry.raw == INQUIRY_DATA_OPTICAL_DRIVE  # trimmed to its length
    assert inquiry.peripheral_qualifier == PeripheralQualifier.CONNECTED
    assert inquiry.peripheral_device_type == PeripheralDeviceType.CD_DVD
    # The fields without their trailing spaces.
    assert inquiry.vendor == "FAKE"
    assert inquiry.product == "OPTICAL DRIVE"
    assert inquiry.revision == "1.00"


# SPC-3 requires at least 36 bytes; anything shorter is refused, whether the
# device sent fewer or its length byte says fewer.
@pytest.mark.parametrize(
    ("data", "report"),
    [
        (b"", "INQUIRY data is 0 bytes (at least 36 bytes required)"),
        (
            INQUIRY_DATA_OPTICAL_DRIVE[:4],
            "INQUIRY data is 4 bytes (at least 36 bytes required)",
        ),
        (
            INQUIRY_DATA_OPTICAL_DRIVE[:35],
            "INQUIRY data is 35 bytes (at least 36 bytes required)",
        ),
        (  # additional length 30: 35 bytes in all, though 96 were sent
            PADDED[:4] + bytes([30]) + PADDED[5:],
            "INQUIRY data is 35 bytes (at least 36 bytes required)",
        ),
    ],
)
def test_data_shorter_than_spc_3_requires_is_refused(
    data: bytes,
    report: str,
) -> None:
    with pytest.raises(InquiryDataError) as error_info:
        # It raises, so there is no result to use.
        _ = InquiryData.parse(data)
    assert str(error_info.value) == report


def test_a_field_ends_at_its_first_null() -> None:
    vendor = b"FAKE\0\0\0\0"
    inquiry = InquiryData.parse(PADDED[:8] + vendor + PADDED[16:])
    assert inquiry.vendor == "FAKE"


def test_unprintable_bytes_are_shown_as_question_marks() -> None:
    vendor = b"FA\x1bE\xffKE "  # an escape, and a byte that isn't ASCII
    inquiry = InquiryData.parse(PADDED[:8] + vendor + PADDED[16:])
    assert inquiry.vendor == "FA?E?KE"


# The values are written out from SPC-3's tables 82 and 83 rather than read from
# the module, so a wrong one can't pass unnoticed.
def test_the_qualifiers_match_spc_3() -> None:
    assert {member.name: member.value for member in PeripheralQualifier} == {
        "CONNECTED": 0b000,
        "NOT_CONNECTED": 0b001,
        "NOT_SUPPORTED": 0b011,
    }


def test_the_device_types_match_spc_3() -> None:
    assert {member.name: member.value for member in PeripheralDeviceType} == {
        "DIRECT_ACCESS_BLOCK": 0x00,
        "SEQUENTIAL_ACCESS": 0x01,
        "PRINTER": 0x02,
        "PROCESSOR": 0x03,
        "WRITE_ONCE": 0x04,
        "CD_DVD": 0x05,
        "SCANNER": 0x06,
        "OPTICAL_MEMORY": 0x07,
        "MEDIUM_CHANGER": 0x08,
        "COMMUNICATIONS": 0x09,
        "OBSOLETE_0A": 0x0A,
        "OBSOLETE_0B": 0x0B,
        "STORAGE_ARRAY_CONTROLLER": 0x0C,
        "ENCLOSURE_SERVICES": 0x0D,
        "SIMPLIFIED_DIRECT_ACCESS": 0x0E,
        "OPTICAL_CARD_READER_WRITER": 0x0F,
        "BRIDGE_CONTROLLER_COMMANDS": 0x10,
        "OBJECT_BASED_STORAGE": 0x11,
        "AUTOMATION_DRIVE_INTERFACE": 0x12,
        "WELL_KNOWN_LOGICAL_UNIT": 0x1E,
        "UNKNOWN": 0x1F,
    }


# The reports are written out, so a wrong meaning or format can't pass
# unnoticed.
@pytest.mark.parametrize(
    ("device_type", "report"),
    [
        (0x00, "0x00: direct access block device, such as a magnetic disk"),
        (0x01, "0x01: sequential-access device, such as a magnetic tape"),
        (0x02, "0x02: printer device"),
        (0x03, "0x03: processor device"),
        (0x04, "0x04: write-once device, such as some optical disks"),
        (0x05, "0x05: CD/DVD device"),
        (0x06, "0x06: scanner device (obsolete)"),
        (0x07, "0x07: optical memory device, such as some optical disks"),
        (0x08, "0x08: medium changer device, such as a jukebox"),
        (0x09, "0x09: communications device (obsolete)"),
        (0x0A, "0x0A: obsolete"),
        (0x0B, "0x0B: obsolete"),
        (0x0C, "0x0C: storage array controller device, such as RAID"),
        (0x0D, "0x0D: enclosure services device"),
        (
            0x0E,
            "0x0E: simplified direct-access device, such as a magnetic disk",
        ),
        (0x0F, "0x0F: optical card reader/writer device"),
        (0x10, "0x10: bridge controller commands"),
        (0x11, "0x11: object-based storage device"),
        (0x12, "0x12: automation/drive interface"),
        (0x1E, "0x1E: well known logical unit"),
        (0x1F, "0x1F: unknown or no device type"),
        (DEVICE_TYPE_NOT_LISTED, "0x13: unrecognized"),
    ],
)
def test_each_device_type_report(
    device_type: int,
    report: str,
) -> None:
    inquiry = _with_first_byte(device_type)
    assert (
        inquiry.peripheral_device_type_report() == f"SCSI device type {report}"
    )


@pytest.mark.parametrize(
    ("qualifier", "report"),
    [
        (0b000, "000b: connected"),
        (0b001, "001b: not connected"),
        (0b011, "011b: no device can be connected here"),
        (QUALIFIER_NOT_LISTED, "010b: unrecognized"),
        (0b100, "100b: vendor specific"),
        (0b101, "101b: vendor specific"),
        (0b110, "110b: vendor specific"),
        (0b111, "111b: vendor specific"),
    ],
)
def test_each_qualifier_report(
    qualifier: int,
    report: str,
) -> None:
    inquiry = _with_first_byte(qualifier << 5 | PeripheralDeviceType.CD_DVD)
    assert inquiry.peripheral_qualifier == qualifier
    assert inquiry.peripheral_qualifier_report() == (
        f"SCSI peripheral qualifier {report}"
    )


def _fuzz_answer(case: int) -> bytes:
    """Return the pseudo-random INQUIRY answer for one fuzzing case.

    Args:
        case: The case's number, which picks its answer.
    """
    seed = case.to_bytes(length=4, byteorder="big")
    size_digest = hashlib.shake_256(b"size" + seed).digest(2)
    size_bytes = int.from_bytes(size_digest, byteorder="big")
    size_bytes %= MAX_FUZZ_SIZE_BYTES + 1
    return hashlib.shake_256(b"data" + seed).digest(size_bytes)


def _check_parse(answer: bytes) -> None:
    """Parse one answer and check that what came out is consistent.

    Args:
        answer: The answer to parse.
    """
    try:
        inquiry = InquiryData.parse(answer)
    except InquiryDataError:
        # Refused only when too short, by its size or by its length byte.
        assert len(answer) < MIN_SIZE_BYTES or (
            answer[LENGTH_BYTE] < MIN_SIZE_BYTES - HEADER_SIZE_BYTES
        )
        return
    assert len(inquiry.raw) >= MIN_SIZE_BYTES
    assert answer.startswith(inquiry.raw)
    assert inquiry.peripheral_qualifier in range(QUALIFIER_COUNT)
    assert inquiry.peripheral_device_type in range(DEVICE_TYPE_COUNT)
    assert inquiry.peripheral_device_type_report()
    assert inquiry.peripheral_qualifier_report()
    for text in (inquiry.vendor, inquiry.product, inquiry.revision):
        assert text.isprintable()
        assert text.isascii()


def test_any_answer_is_parsed_or_refused() -> None:
    for case in range(FUZZ_CASES):
        answer = _fuzz_answer(case)
        try:
            _check_parse(answer)
        except Exception as error:
            error.add_note(f"fuzzing case {case}: [{answer.hex(' ')}]")
            raise
