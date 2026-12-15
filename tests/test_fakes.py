# SPDX-License-Identifier: GPL-3.0-or-later
"""The test stand-ins themselves behave as the tests rely on."""

import pytest

from disc_badger.disc import UnreadError
from disc_badger.drive.commands import EJECT, INQUIRY
from disc_badger.drive.inquiry import (
    InquiryData,
    PeripheralDeviceType,
    PeripheralQualifier,
)
from tests.fakes import (
    GOOD,
    OPTICAL_DRIVE,
    SectorSourceFake,
    TransportFake,
    inquiry_answer_for,
)


def test_transport_fake_answers_inquiry_as_an_optical_drive() -> None:
    fake = TransportFake()  # no answers in its list
    assert fake.send(INQUIRY) == OPTICAL_DRIVE
    assert fake.send(INQUIRY) == OPTICAL_DRIVE  # it isn't used up
    assert fake.sent == [(INQUIRY.cdb, INQUIRY.timeout_s)] * 2


def test_inquiry_answer_for_sets_the_type_and_qualifier() -> None:
    answer = inquiry_answer_for(
        PeripheralDeviceType.PRINTER,
        qualifier=PeripheralQualifier.NOT_CONNECTED,
    )
    inquiry = InquiryData.parse(answer.data)
    assert inquiry is not None
    assert inquiry.peripheral_device_type == PeripheralDeviceType.PRINTER
    assert inquiry.peripheral_qualifier == PeripheralQualifier.NOT_CONNECTED


def test_transport_fake_fails_when_it_has_no_answer_left() -> None:
    fake = TransportFake(GOOD)
    assert fake.send(EJECT) == GOOD
    with pytest.raises(AssertionError, match="no answer left for CDB"):
        # It raises, so there is no result to use.
        _ = fake.send(EJECT)


def test_transport_fake_reports_an_unused_answer() -> None:
    _ = TransportFake(GOOD)  # made, but never sent anything
    with pytest.raises(AssertionError, match="answers never used"):
        TransportFake.check_all_answered()


def test_transport_fake_refuses_commands_once_disconnected() -> None:
    fake = TransportFake()
    fake.disconnect()
    with pytest.raises(RuntimeError, match="disconnected"):
        # It raises, so there is no result to use.
        _ = fake.send(EJECT)
    assert fake.sent == []


def test_sector_source_fake_reads_its_sectors_and_zeros() -> None:
    fake = SectorSourceFake(
        sector_count=4,
        sectors={1: b"\x01" * 2048, 2: b"ab"},
    )
    data = fake.read(lba=0, count=3)
    assert data == bytes(2048) + b"\x01" * 2048 + b"ab".ljust(2048, b"\0")
    assert fake.reads == [(0, 3)]


@pytest.mark.parametrize(
    ("lba", "count", "unread_lba"),
    [(1, 2, 2), (3, 2, 4), (4, 1, 4), (1, 4, 2)],
    ids=["unread sector", "runs past the end", "past the end", "lowest of two"],
)
def test_sector_source_fake_names_the_first_sector_it_cant_supply(
    lba: int,
    count: int,
    unread_lba: int,
) -> None:
    fake = SectorSourceFake(sector_count=4, unread=[2])
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = fake.read(lba=lba, count=count)
    assert error_info.value.lba == unread_lba


def test_sector_source_fake_refuses_what_no_source_could_be_asked() -> None:
    with pytest.raises(ValueError, match="longer than 2,048 bytes"):
        # It raises, so there is no result to use.
        _ = SectorSourceFake(sector_count=1, sectors={0: bytes(2049)})
    fake = SectorSourceFake(sector_count=1)
    for lba, count in [(-1, 1), (0, 0)]:
        with pytest.raises(ValueError, match="no sectors to read"):
            # It raises, so there is no result to use.
            _ = fake.read(lba=lba, count=count)
