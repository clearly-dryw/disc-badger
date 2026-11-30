# SPDX-License-Identifier: GPL-3.0-or-later
"""The test stand-ins themselves behave as the tests rely on."""

import pytest

from disc_badger.drive.commands import EJECT, INQUIRY
from disc_badger.drive.inquiry import (
    InquiryData,
    PeripheralDeviceType,
    PeripheralQualifier,
)
from tests.fakes import (
    GOOD,
    OPTICAL_DRIVE,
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
