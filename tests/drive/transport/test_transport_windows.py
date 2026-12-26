# SPDX-License-Identifier: GPL-3.0-or-later

import ctypes
import hashlib

import pytest

from disc_badger.drive import Drive
from disc_badger.drive.commands import make_eject, make_inquiry
from disc_badger.drive.scsi_status import ScsiStatus
from disc_badger.drive.sense_data import SenseCode, SenseData
from disc_badger.drive.transport import (
    DriveAnswer,
    DriveConnectError,
    DriveConnectReason,
    DriveDescription,
    DriveListError,
    OsFailure,
    OsFailureKind,
)
from disc_badger.drive.transport.transport_windows import (
    FILE_SHARE_READ_WRITE,
    GENERIC_READ_WRITE,
    IOCTL_SCSI_PASS_THROUGH_DIRECT,
    IOCTL_STORAGE_QUERY_PROPERTY,
    NO_ACCESS,
    OPEN_EXISTING,
    PAGE_SIZE_BYTES,
    PROPERTY_STANDARD_QUERY,
    SCSI_IOCTL_DATA_IN,
    SCSI_IOCTL_DATA_UNSPECIFIED,
    SENSE_DATA_SIZE_BYTES,
    STORAGE_DEVICE_PROPERTY,
    BusType,
    DriveDescriptionError,
    DriveType,
    ErrorCode,
    ScsiPassThroughBuffer,
    ScsiPassThroughDirect,
    StorageDeviceDescriptor,
    StoragePropertyQuery,
    TransportWindows,
    bus_type_report,
    connect_reason,
    describe_drive,
    device_path,
    drive_type_reason,
    drive_type_report,
    list_optical_drives,
    make_data_buffer,
    make_pass_through_buffer,
    normalize_name,
    os_failure_kind,
    parse_command_result,
    parse_drive_description,
    root_path,
)
from tests.fakes import (
    DEVICE_HANDLE,
    ERROR_GEN_FAILURE,
    INQUIRY_DATA_OPTICAL_DRIVE,
    SENSE_DATA_TRAY_LOCKED_DESCRIPTOR,
    SENSE_DATA_TRAY_LOCKED_FIXED,
    STORAGE_DESCRIPTOR_OPTICAL_DRIVE,
    TransportWindowsCFake,
    WindowsAnswer,
)

# Commands to send, built once for every test.
INQUIRY = make_inquiry()
EJECT = make_eject()

# The layout the 64-bit C headers give, padding included. It's written out
# rather than computed, so the tests compare ctypes with the headers, not with
# itself.
PASS_THROUGH_SIZE_BYTES = 56  # ScsiPassThroughDirect
SENSE_OFFSET_BYTES = 60  # where Sense starts in ScsiPassThroughBuffer
PASS_THROUGH_BUFFER_SIZE_BYTES = 312  # ScsiPassThroughBuffer

# A drive type Microsoft's page doesn't list, as a later Windows might add.
DRIVE_TYPE_NOT_LISTED = 7

# Drives C: (a hard disk), E: and G: (optical), and H: (a USB stick).
DRIVE_TYPES = {
    "C:\\": DriveType.FIXED,
    "E:\\": DriveType.CDROM,
    "G:\\": DriveType.CDROM,
    "H:\\": DriveType.REMOVABLE,
}


@pytest.mark.parametrize("name", ["D", "D:", "D:\\", "d:", "\\\\.\\D:", " D: "])
def test_drive_names(name: str) -> None:
    assert normalize_name(name) == "D:"


@pytest.mark.parametrize("name", ["", "DF", "1:", "D:\\Videos", "/dev/sr0"])
def test_not_a_drive_name(name: str) -> None:
    with pytest.raises(ValueError, match="isn't a drive letter"):
        # It raises, so there is no result to use.
        _ = normalize_name(name)


@pytest.mark.parametrize("name", ["", "  "])
def test_an_empty_name_says_so(name: str) -> None:
    with pytest.raises(ValueError, match=r"^an empty name isn't a drive"):
        # It raises, so there is no result to use.
        _ = normalize_name(name)


def test_each_function_gets_the_form_of_name_it_takes() -> None:
    assert root_path("D:") == "D:\\"  # a volume's root directory
    assert device_path("D:") == "\\\\.\\D:"  # the drive itself


def test_structure_layout_matches_windows() -> None:
    """TC-DRIVE-001: sizes and the sense offset."""
    assert ctypes.sizeof(ScsiPassThroughDirect) == PASS_THROUGH_SIZE_BYTES
    assert ScsiPassThroughBuffer.Sense.offset == SENSE_OFFSET_BYTES
    buffer_size_bytes = ctypes.sizeof(ScsiPassThroughBuffer)
    assert buffer_size_bytes == PASS_THROUGH_BUFFER_SIZE_BYTES


# Where each field starts, from the 64-bit C headers. Checking every one catches
# two fields of the same size swapped, which the sizes alone can't.
@pytest.mark.parametrize(
    ("field", "offset_bytes"),
    [
        ("Length", 0),
        ("ScsiStatus", 2),
        ("PathId", 3),
        ("TargetId", 4),
        ("Lun", 5),
        ("CdbLength", 6),
        ("SenseInfoLength", 7),
        ("DataIn", 8),
        ("DataTransferLength", 12),
        ("TimeOutValue", 16),
        ("DataBuffer", 24),
        ("SenseInfoOffset", 32),
        ("Cdb", 36),
    ],
)
def test_each_pass_through_field_is_where_windows_reads_it(
    field: str,
    offset_bytes: int,
) -> None:
    assert getattr(ScsiPassThroughDirect, field).offset == offset_bytes


def test_the_filler_puts_sense_data_where_windows_expects_it() -> None:
    assert ScsiPassThroughBuffer.Filler.offset == PASS_THROUGH_SIZE_BYTES


# The values are written out from Microsoft's documentation and the SDK headers
# (`transport_windows` links them) rather than imported, so a wrong value in the
# module can't pass unnoticed. The other tests then use the names.
def test_windows_values_match_the_documentation() -> None:
    constants = {
        "IOCTL_SCSI_PASS_THROUGH_DIRECT": IOCTL_SCSI_PASS_THROUGH_DIRECT,
        "SCSI_IOCTL_DATA_IN": SCSI_IOCTL_DATA_IN,
        "SCSI_IOCTL_DATA_UNSPECIFIED": SCSI_IOCTL_DATA_UNSPECIFIED,
        "PAGE_SIZE_BYTES": PAGE_SIZE_BYTES,
        "GENERIC_READ_WRITE": GENERIC_READ_WRITE,
        "FILE_SHARE_READ_WRITE": FILE_SHARE_READ_WRITE,
        "OPEN_EXISTING": OPEN_EXISTING,
        "SENSE_DATA_SIZE_BYTES": SENSE_DATA_SIZE_BYTES,
        "IOCTL_STORAGE_QUERY_PROPERTY": IOCTL_STORAGE_QUERY_PROPERTY,
        "STORAGE_DEVICE_PROPERTY": STORAGE_DEVICE_PROPERTY,
        "PROPERTY_STANDARD_QUERY": PROPERTY_STANDARD_QUERY,
        "NO_ACCESS": NO_ACCESS,
    }
    assert constants == {
        "IOCTL_SCSI_PASS_THROUGH_DIRECT": 0x4D014,
        "SCSI_IOCTL_DATA_IN": 1,
        "SCSI_IOCTL_DATA_UNSPECIFIED": 2,
        "PAGE_SIZE_BYTES": 4096,
        "GENERIC_READ_WRITE": 0xC0000000,
        "FILE_SHARE_READ_WRITE": 3,
        "OPEN_EXISTING": 3,
        "SENSE_DATA_SIZE_BYTES": 252,  # the most SPC-3 section 4.5.3 allows
        "IOCTL_STORAGE_QUERY_PROPERTY": 0x2D1400,
        "STORAGE_DEVICE_PROPERTY": 0,
        "PROPERTY_STANDARD_QUERY": 0,
        "NO_ACCESS": 0,
    }
    assert {member.name: member.value for member in DriveType} == {
        "UNKNOWN": 0,
        "NO_ROOT_DIR": 1,
        "REMOVABLE": 2,
        "FIXED": 3,
        "REMOTE": 4,
        "CDROM": 5,
        "RAMDISK": 6,
    }
    assert {member.name: member.value for member in ErrorCode} == {
        "INVALID_FUNCTION": 1,
        "FILE_NOT_FOUND": 2,
        "PATH_NOT_FOUND": 3,
        "ACCESS_DENIED": 5,
        "INVALID_HANDLE": 6,
        "NOT_READY": 21,
        "NOT_SUPPORTED": 50,
        "DEV_NOT_EXIST": 55,
        "INVALID_PARAMETER": 87,
        "SEM_TIMEOUT": 121,
        "IO_DEVICE": 1117,
        "DEVICE_NOT_CONNECTED": 1167,
    }
    assert {member.name: member.value for member in BusType} == {
        "UNKNOWN": 0x00,
        "SCSI": 0x01,
        "ATAPI": 0x02,
        "ATA": 0x03,
        "IEEE_1394": 0x04,
        "SSA": 0x05,
        "FIBRE": 0x06,
        "USB": 0x07,
        "RAID": 0x08,
        "ISCSI": 0x09,
        "SAS": 0x0A,
        "SATA": 0x0B,
        "SD": 0x0C,
        "MMC": 0x0D,
        "VIRTUAL": 0x0E,
        "FILE_BACKED_VIRTUAL": 0x0F,
        "SPACES": 0x10,
        "NVME": 0x11,
        "SCM": 0x12,
        "UFS": 0x13,
        "NVMEOF": 0x14,
    }


def test_the_pass_through_buffer_carries_the_command() -> None:
    pass_through_buffer = make_pass_through_buffer(
        command=EJECT,
        data_buffer=None,
    )
    pass_through = pass_through_buffer.pass_through
    assert pass_through.Length == PASS_THROUGH_SIZE_BYTES
    assert pass_through.CdbLength == len(EJECT.cdb)
    assert pass_through.SenseInfoLength == SENSE_DATA_SIZE_BYTES
    assert pass_through.SenseInfoOffset == SENSE_OFFSET_BYTES
    assert pass_through.DataIn == SCSI_IOCTL_DATA_UNSPECIFIED
    assert pass_through.DataTransferLength == 0  # eject moves no data
    assert pass_through.DataBuffer is None
    assert pass_through.TimeOutValue == EJECT.timeout_s
    padding = bytes(len(pass_through.Cdb) - len(EJECT.cdb))
    assert bytes(pass_through.Cdb) == EJECT.cdb + padding


def test_a_command_that_receives_no_data_gets_no_data_buffer() -> None:
    assert make_data_buffer(EJECT) is None


def test_a_data_buffer_is_page_aligned_and_the_size_asked_for() -> None:
    data_buffer = make_data_buffer(INQUIRY)
    assert data_buffer is not None
    assert len(data_buffer) == INQUIRY.data_in_size_bytes
    assert ctypes.addressof(data_buffer) % PAGE_SIZE_BYTES == 0


def test_the_pass_through_buffer_points_at_the_data_buffer() -> None:
    data_buffer = make_data_buffer(INQUIRY)
    assert data_buffer is not None
    pass_through_buffer = make_pass_through_buffer(
        command=INQUIRY,
        data_buffer=data_buffer,
    )
    pass_through = pass_through_buffer.pass_through
    assert pass_through.DataIn == SCSI_IOCTL_DATA_IN
    assert pass_through.DataTransferLength == len(data_buffer)
    assert pass_through.DataBuffer == ctypes.addressof(data_buffer)


def _parse_inquiry_result(
    scsi_status: int,
    received_size_bytes: int,
) -> DriveAnswer | OsFailure:
    """Return the result of an INQUIRY the drive answered as given.

    The data buffer holds the optical drive's INQUIRY data.

    Args:
        scsi_status: The status the drive answered with.
        received_size_bytes: How many bytes of the data Windows says arrived.
    """
    data_buffer = make_data_buffer(INQUIRY)
    assert data_buffer is not None
    data_buffer[: len(INQUIRY_DATA_OPTICAL_DRIVE)] = INQUIRY_DATA_OPTICAL_DRIVE
    pass_through_buffer = make_pass_through_buffer(
        command=INQUIRY,
        data_buffer=data_buffer,
    )
    pass_through_buffer.pass_through.ScsiStatus = scsi_status
    pass_through_buffer.pass_through.DataTransferLength = received_size_bytes
    return parse_command_result(
        pass_through_buffer=pass_through_buffer,
        data_buffer=data_buffer,
        os_error=None,
    )


def test_received_data_is_what_arrived() -> None:
    arrived_size_bytes = len(INQUIRY_DATA_OPTICAL_DRIVE)  # fewer than asked for
    answer = _parse_inquiry_result(
        scsi_status=ScsiStatus.GOOD,
        received_size_bytes=arrived_size_bytes,
    )
    assert answer == DriveAnswer(
        scsi_status=ScsiStatus.GOOD,
        sense_data=None,
        data=INQUIRY_DATA_OPTICAL_DRIVE,
    )


def test_a_count_past_the_buffer_reads_no_further_than_it() -> None:
    answer = _parse_inquiry_result(
        scsi_status=ScsiStatus.GOOD,
        received_size_bytes=INQUIRY.data_in_size_bytes + 1,
    )
    assert isinstance(answer, DriveAnswer)
    assert len(answer.data) == INQUIRY.data_in_size_bytes


def test_a_refused_command_has_no_data() -> None:
    answer = _parse_inquiry_result(
        scsi_status=ScsiStatus.CHECK_CONDITION,
        received_size_bytes=len(INQUIRY_DATA_OPTICAL_DRIVE),
    )
    assert isinstance(answer, DriveAnswer)
    assert answer.data == b""


def test_a_delivered_command_returns_the_drives_answer() -> None:
    pass_through_buffer = make_pass_through_buffer(
        command=EJECT,
        data_buffer=None,
    )
    # Answer as a drive refusing the command would.
    pass_through_buffer.pass_through.ScsiStatus = ScsiStatus.CHECK_CONDITION
    sense_sent = SENSE_DATA_TRAY_LOCKED_FIXED
    pass_through_buffer.Sense[: len(sense_sent)] = list(sense_sent)
    answer = parse_command_result(
        pass_through_buffer=pass_through_buffer,
        data_buffer=None,
        os_error=None,
    )
    assert answer == DriveAnswer(
        scsi_status=ScsiStatus.CHECK_CONDITION,
        sense_data=SenseData(
            raw=sense_sent,  # what the drive sent, not the whole buffer
            deferred=False,
            sense_code=SenseCode(
                sense_key=0x5,  # ILLEGAL REQUEST
                asc=0x53,  # MEDIUM REMOVAL PREVENTED, with the ASCQ
                ascq=0x02,
            ),
        ),
    )


def test_an_undelivered_command_returns_the_os_error() -> None:
    answer = parse_command_result(
        pass_through_buffer=make_pass_through_buffer(
            command=EJECT,
            data_buffer=None,
        ),
        data_buffer=None,
        os_error=ErrorCode.SEM_TIMEOUT,  # the drive stopped answering
    )
    assert answer == OsFailure(
        kind=OsFailureKind.TIMEOUT,
        os_error=ErrorCode.SEM_TIMEOUT,
        # Written out, so a wrong format or number can't pass unnoticed.
        os_report="Windows error 121",
    )


@pytest.mark.parametrize(
    ("os_error", "kind"),
    [
        (ErrorCode.SEM_TIMEOUT, OsFailureKind.TIMEOUT),
        (ErrorCode.ACCESS_DENIED, OsFailureKind.DENIED),
        (ErrorCode.FILE_NOT_FOUND, OsFailureKind.GONE),
        (ErrorCode.PATH_NOT_FOUND, OsFailureKind.GONE),
        (ErrorCode.INVALID_HANDLE, OsFailureKind.GONE),
        (ErrorCode.DEV_NOT_EXIST, OsFailureKind.GONE),
        (ErrorCode.DEVICE_NOT_CONNECTED, OsFailureKind.GONE),
        (ErrorCode.NOT_READY, OsFailureKind.NO_MEDIUM),
        (ErrorCode.NOT_SUPPORTED, OsFailureKind.INVALID),
        (ErrorCode.INVALID_PARAMETER, OsFailureKind.INVALID),
        (ErrorCode.IO_DEVICE, OsFailureKind.TRANSPORT),
        (ERROR_GEN_FAILURE, OsFailureKind.UNRECOGNIZED),
        (ErrorCode.INVALID_FUNCTION, OsFailureKind.UNRECOGNIZED),  # any other
    ],
)
def test_os_failure_kinds(
    os_error: int,
    kind: OsFailureKind,
) -> None:
    assert os_failure_kind(os_error) is kind


@pytest.mark.parametrize(
    ("drive_type", "reason"),
    [
        (DriveType.NO_ROOT_DIR, DriveConnectReason.NO_SUCH_DRIVE),
        (DriveType.FIXED, DriveConnectReason.NOT_OPTICAL),
        (DriveType.REMOVABLE, DriveConnectReason.NOT_OPTICAL),
        (DriveType.REMOTE, DriveConnectReason.NOT_OPTICAL),
        (DriveType.UNKNOWN, DriveConnectReason.NOT_OPTICAL),
        (DriveType.RAMDISK, DriveConnectReason.NOT_OPTICAL),
        (DRIVE_TYPE_NOT_LISTED, DriveConnectReason.NOT_OPTICAL),
    ],
)
def test_drive_type_reasons(
    drive_type: int,
    reason: DriveConnectReason,
) -> None:
    assert drive_type_reason(drive_type) is reason


# Written out, so a wrong format or number can't pass unnoticed.
@pytest.mark.parametrize(
    ("drive_type", "report"),
    [
        (DriveType.UNKNOWN, "Windows drive type 0: unknown type"),
        (DriveType.NO_ROOT_DIR, "Windows drive type 1: nothing at that letter"),
        (
            DriveType.REMOVABLE,
            "Windows drive type 2: removable drive, such as a USB stick",
        ),
        (
            DriveType.FIXED,
            "Windows drive type 3: fixed drive, such as a hard disk",
        ),
        (DriveType.REMOTE, "Windows drive type 4: network drive"),
        (DriveType.CDROM, "Windows drive type 5: optical drive"),
        (DriveType.RAMDISK, "Windows drive type 6: RAM disk"),
        (DRIVE_TYPE_NOT_LISTED, "Windows drive type 7: unrecognized"),
    ],
)
def test_drive_type_reports(
    drive_type: int,
    report: str,
) -> None:
    assert drive_type_report(drive_type) == report


@pytest.mark.parametrize(
    ("os_error", "reason"),
    [
        (ErrorCode.FILE_NOT_FOUND, DriveConnectReason.NO_SUCH_DRIVE),
        (ErrorCode.PATH_NOT_FOUND, DriveConnectReason.NO_SUCH_DRIVE),
        (ErrorCode.INVALID_FUNCTION, DriveConnectReason.REFUSED),
        (ErrorCode.ACCESS_DENIED, DriveConnectReason.DENIED),
        (ERROR_GEN_FAILURE, DriveConnectReason.UNRECOGNIZED),  # any other
    ],
)
def test_connect_reasons(
    os_error: int,
    reason: DriveConnectReason,
) -> None:
    assert connect_reason(os_error) is reason


def test_connect_gets_a_shared_read_write_handle() -> None:
    c_calls = TransportWindowsCFake()
    _ = TransportWindows(drive_name="D:", c_calls=c_calls)
    assert c_calls.calls == [
        ("get_drive_type", "D:\\"),
        (
            "create_file",
            "\\\\.\\D:",
            GENERIC_READ_WRITE,
            FILE_SHARE_READ_WRITE,
            OPEN_EXISTING,
        ),
    ]


@pytest.mark.parametrize(
    ("drive_type", "reason"),
    [
        (DriveType.NO_ROOT_DIR, DriveConnectReason.NO_SUCH_DRIVE),
        (DriveType.FIXED, DriveConnectReason.NOT_OPTICAL),
    ],
)
def test_a_drive_that_isnt_optical_never_gets_a_handle(
    drive_type: int,
    reason: DriveConnectReason,
) -> None:
    c_calls = TransportWindowsCFake(drive_type=drive_type)
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = TransportWindows(drive_name="C:", c_calls=c_calls)
    assert error_info.value.reason is reason
    assert error_info.value.os_error is None
    assert error_info.value.report == drive_type_report(drive_type)
    assert c_calls.calls == [("get_drive_type", "C:\\")]


def test_a_refused_connection_says_why() -> None:
    c_calls = TransportWindowsCFake(
        device_handle=None,
        os_error=ErrorCode.INVALID_FUNCTION,
    )
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = TransportWindows(drive_name="D:", c_calls=c_calls)
    assert error_info.value.reason is DriveConnectReason.REFUSED
    assert error_info.value.os_error == ErrorCode.INVALID_FUNCTION
    # Written out, so a wrong format or number can't pass unnoticed.
    assert error_info.value.report == "Windows error 1"


def test_connect_needs_a_normalized_name() -> None:
    c_calls = TransportWindowsCFake()
    with pytest.raises(ValueError, match="isn't a normalized drive name"):
        # It raises, so there is no result to use.
        _ = TransportWindows(drive_name="d", c_calls=c_calls)
    assert c_calls.calls == []


def test_send_passes_the_command_and_returns_the_answer() -> None:
    c_calls = TransportWindowsCFake()
    transport = TransportWindows(drive_name="D:", c_calls=c_calls)
    answer = transport.send(EJECT)
    assert c_calls.calls[-1] == (
        "device_io_control",
        DEVICE_HANDLE,
        IOCTL_SCSI_PASS_THROUGH_DIRECT,
        EJECT.cdb,
    )
    assert answer == DriveAnswer(scsi_status=ScsiStatus.GOOD, sense_data=None)


@pytest.mark.parametrize(
    "sense_sent",
    [SENSE_DATA_TRAY_LOCKED_FIXED, SENSE_DATA_TRAY_LOCKED_DESCRIPTOR],
    ids=["fixed format", "descriptor format"],
)
def test_send_returns_a_refusal_and_its_sense_data(sense_sent: bytes) -> None:
    c_calls = TransportWindowsCFake(
        windows_answer=WindowsAnswer(
            scsi_status=ScsiStatus.CHECK_CONDITION,
            sense_data=sense_sent,
        ),
    )
    transport = TransportWindows(drive_name="D:", c_calls=c_calls)
    answer = transport.send(EJECT)
    assert answer == DriveAnswer(
        scsi_status=ScsiStatus.CHECK_CONDITION,
        sense_data=SenseData(
            raw=sense_sent,
            deferred=False,
            sense_code=SenseCode(
                sense_key=0x5,  # ILLEGAL REQUEST
                asc=0x53,  # MEDIUM REMOVAL PREVENTED, with the ASCQ
                ascq=0x02,
            ),
        ),
    )


def test_send_returns_the_data_the_drive_sends() -> None:
    c_calls = TransportWindowsCFake(
        windows_answer=WindowsAnswer(data=INQUIRY_DATA_OPTICAL_DRIVE),
    )
    transport = TransportWindows(drive_name="D:", c_calls=c_calls)
    answer = transport.send(INQUIRY)
    assert answer == DriveAnswer(
        scsi_status=ScsiStatus.GOOD,
        sense_data=None,
        data=INQUIRY_DATA_OPTICAL_DRIVE,  # 36 bytes of the 96 asked for
    )


def test_a_drive_connects_through_the_windows_transport() -> None:
    c_calls = TransportWindowsCFake(
        windows_answer=WindowsAnswer(data=INQUIRY_DATA_OPTICAL_DRIVE),
    )
    _ = Drive(TransportWindows(drive_name="D:", c_calls=c_calls))
    cdbs_sent = [
        call[3] for call in c_calls.calls if call[0] == "device_io_control"
    ]
    assert cdbs_sent == [INQUIRY.cdb]


def test_send_reports_an_undelivered_command() -> None:
    c_calls = TransportWindowsCFake(
        windows_answer=None,
        os_error=ErrorCode.SEM_TIMEOUT,
    )
    transport = TransportWindows(drive_name="D:", c_calls=c_calls)
    answer = transport.send(EJECT)
    assert isinstance(answer, OsFailure)
    assert answer.os_error == ErrorCode.SEM_TIMEOUT
    assert answer.kind is OsFailureKind.TIMEOUT


def test_disconnect_closes_the_handle_once() -> None:
    c_calls = TransportWindowsCFake()
    transport = TransportWindows(drive_name="D:", c_calls=c_calls)
    transport.disconnect()
    transport.disconnect()
    assert c_calls.calls.count(("close_handle", DEVICE_HANDLE)) == 1
    with pytest.raises(RuntimeError, match="disconnected"):
        # It raises, so there is no result to use.
        _ = transport.send(EJECT)


def test_the_optical_drives_are_the_letters_windows_lists_as_optical() -> None:
    c_calls = TransportWindowsCFake(drive_types=DRIVE_TYPES)
    assert list_optical_drives(c_calls) == ["E:", "G:"]
    # Only the letters in use are asked about, in order; nothing else is called.
    assert c_calls.calls == [
        ("get_logical_drives",),
        ("get_drive_type", "C:\\"),
        ("get_drive_type", "E:\\"),
        ("get_drive_type", "G:\\"),
        ("get_drive_type", "H:\\"),
    ]


def test_no_drives_are_listed_if_the_letters_in_use_are_unknown() -> None:
    c_calls = TransportWindowsCFake(
        drive_types=DRIVE_TYPES,
        os_error=ERROR_GEN_FAILURE,
    )
    c_calls.letters_in_use = 0  # GetLogicalDrives failed
    with pytest.raises(DriveListError) as error_info:
        # It raises, so there is no result to use.
        _ = list_optical_drives(c_calls)
    assert error_info.value.failure_reason() == "Windows error 31: unrecognized"
    assert c_calls.calls == [("get_logical_drives",)]


# Drive descriptions ---------------------------------------------------------

# The layouts the 64-bit C headers give, padding included, written out.
STORAGE_PROPERTY_QUERY_SIZE_BYTES = 12
STORAGE_DEVICE_DESCRIPTOR_SIZE_BYTES = 40

FAKE_DESCRIPTION = DriveDescription(
    vendor="FAKE",
    product="OPTICAL DRIVE",
    revision="1.00",
    connection="USB",
)

# Windows' answer is untrusted, like the drive's, so the parser must cope with
# any bytes at all, raising only DriveDescriptionError. The answers are
# pseudo-random, from SHAKE-256, so every run checks the same ones.
DESCRIPTION_FUZZ_CASES = 3000
DESCRIPTOR_FUZZ_MAX_SIZE_BYTES = 200


def test_description_structure_layouts_match_windows() -> None:
    query_size_bytes = ctypes.sizeof(StoragePropertyQuery)
    assert query_size_bytes == STORAGE_PROPERTY_QUERY_SIZE_BYTES
    descriptor_size_bytes = ctypes.sizeof(StorageDeviceDescriptor)
    assert descriptor_size_bytes == STORAGE_DEVICE_DESCRIPTOR_SIZE_BYTES


@pytest.mark.parametrize(
    ("field", "offset_bytes"),
    [
        ("Version", 0),
        ("Size", 4),
        ("DeviceType", 8),
        ("DeviceTypeModifier", 9),
        ("RemovableMedia", 10),
        ("CommandQueueing", 11),
        ("VendorIdOffset", 12),
        ("ProductIdOffset", 16),
        ("ProductRevisionOffset", 20),
        ("SerialNumberOffset", 24),
        ("BusType", 28),
        ("RawPropertiesLength", 32),
        ("RawDeviceProperties", 36),
    ],
)
def test_each_descriptor_field_is_where_windows_writes_it(
    field: str,
    offset_bytes: int,
) -> None:
    assert getattr(StorageDeviceDescriptor, field).offset == offset_bytes


@pytest.mark.parametrize(
    ("field", "offset_bytes"),
    [("PropertyId", 0), ("QueryType", 4), ("AdditionalParameters", 8)],
)
def test_each_query_field_is_where_windows_reads_it(
    field: str,
    offset_bytes: int,
) -> None:
    assert getattr(StoragePropertyQuery, field).offset == offset_bytes


def test_a_description_is_read() -> None:
    parsed = parse_drive_description(STORAGE_DESCRIPTOR_OPTICAL_DRIVE)
    assert parsed == FAKE_DESCRIPTION


def _with_field(
    field: str,
    value: int,
) -> bytes:
    """Return the fake descriptor with one 4-byte field changed.

    Args:
        field: The field's name in `StorageDeviceDescriptor`.
        value: The field's new value.
    """
    offset: int = getattr(StorageDeviceDescriptor, field).offset
    raw = bytearray(STORAGE_DESCRIPTOR_OPTICAL_DRIVE)
    raw[offset : offset + 4] = value.to_bytes(length=4, byteorder="little")
    return bytes(raw)


def test_text_with_no_offset_is_none() -> None:
    parsed = parse_drive_description(
        _with_field(field="ProductIdOffset", value=0),
    )
    assert parsed.product is None


@pytest.mark.parametrize(
    "offset",
    [
        1,  # the first byte after where 0 would point
        StorageDeviceDescriptor.VendorIdOffset.offset,  # the offset itself
        StorageDeviceDescriptor.RawDeviceProperties.offset - 1,  # last field
    ],
)
def test_text_inside_the_fields_is_none(offset: int) -> None:
    parsed = parse_drive_description(
        _with_field(field="VendorIdOffset", value=offset),
    )
    assert parsed.vendor is None


def test_text_past_what_windows_returned_is_none() -> None:
    past = len(STORAGE_DESCRIPTOR_OPTICAL_DRIVE)
    parsed = parse_drive_description(
        _with_field(field="VendorIdOffset", value=past),
    )
    assert parsed.vendor is None


def test_a_description_too_short_to_read_is_refused() -> None:
    with pytest.raises(DriveDescriptionError) as error_info:
        # It raises, so there is no result to use.
        _ = parse_drive_description(STORAGE_DESCRIPTOR_OPTICAL_DRIVE[:31])
    assert str(error_info.value) == (
        "Windows drive description is 31 bytes (at least 32 bytes required)"
    )


@pytest.mark.parametrize(
    ("bus_type", "report"),
    [
        (BusType.USB, "USB"),
        (BusType.SATA, "SATA"),
        (BusType.IEEE_1394, "FireWire (IEEE 1394)"),
        (0x15, "Windows bus type 21: unrecognized"),  # BusTypeMax, not a bus
    ],
)
def test_bus_type_reports(
    bus_type: int,
    report: str,
) -> None:
    assert bus_type_report(bus_type) == report


def test_every_listed_bus_type_has_a_meaning() -> None:
    for bus_type in BusType:
        assert "unrecognized" not in bus_type_report(bus_type)


def _fuzz_description(case: int) -> bytes:
    """Return the pseudo-random description for one fuzzing case.

    Args:
        case: The case's number, which picks its description.
    """
    seed = case.to_bytes(length=4, byteorder="big")
    size_digest = hashlib.shake_256(b"size" + seed).digest(2)
    size_bytes = int.from_bytes(size_digest, byteorder="big")
    size_bytes %= DESCRIPTOR_FUZZ_MAX_SIZE_BYTES + 1
    raw = bytearray(hashlib.shake_256(b"data" + seed).digest(size_bytes))
    # Point the offsets inside the answer often, so the text is read too.
    for field in ("VendorIdOffset", "ProductIdOffset", "ProductRevisionOffset"):
        offset: int = getattr(StorageDeviceDescriptor, field).offset
        if len(raw) >= offset + 4:
            raw[offset] %= max(len(raw), 1)
            raw[offset + 1 : offset + 4] = bytes(3)
    return bytes(raw)


def test_any_description_is_read_or_refused() -> None:
    for case in range(DESCRIPTION_FUZZ_CASES):
        raw = _fuzz_description(case)
        try:
            parsed = parse_drive_description(raw)
        except DriveDescriptionError:
            assert len(raw) < StorageDeviceDescriptor.RawPropertiesLength.offset
            continue
        except Exception as error:
            error.add_note(f"fuzzing case {case}: [{raw.hex(' ')}]")
            raise
        for text in (parsed.vendor, parsed.product, parsed.revision):
            assert text is None or (text.isprintable() and text.isascii())


def test_describe_asks_windows_without_access_and_sends_nothing() -> None:
    c_calls = TransportWindowsCFake()
    assert describe_drive(drive_name="E:", c_calls=c_calls) == FAKE_DESCRIPTION
    # Written out, so a wrong call can't pass unnoticed.
    assert c_calls.calls == [
        ("get_drive_type", "E:\\"),
        ("create_file", "\\\\.\\E:", 0, 3, 3),
        ("device_io_control", DEVICE_HANDLE, 0x2D1400, 0, 0, 1024),
        ("close_handle", DEVICE_HANDLE),
    ]


def test_describe_never_touches_a_drive_that_isnt_optical() -> None:
    c_calls = TransportWindowsCFake(drive_type=DriveType.FIXED)
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = describe_drive(drive_name="C:", c_calls=c_calls)
    assert error_info.value.reason is DriveConnectReason.NOT_OPTICAL
    assert c_calls.calls == [("get_drive_type", "C:\\")]


def test_describe_reports_a_refused_handle() -> None:
    c_calls = TransportWindowsCFake(
        device_handle=None,
        os_error=ErrorCode.ACCESS_DENIED,
    )
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = describe_drive(drive_name="E:", c_calls=c_calls)
    assert error_info.value.os_error == ErrorCode.ACCESS_DENIED
    assert error_info.value.reason is DriveConnectReason.DENIED


def test_describe_reports_a_refused_request_and_lets_go_of_the_handle() -> None:
    c_calls = TransportWindowsCFake(os_error=ERROR_GEN_FAILURE)
    c_calls.storage_descriptor = None
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = describe_drive(drive_name="E:", c_calls=c_calls)
    assert error_info.value.os_error == ERROR_GEN_FAILURE
    assert c_calls.calls[-1] == ("close_handle", DEVICE_HANDLE)


def test_describe_reports_a_description_too_short_to_read() -> None:
    c_calls = TransportWindowsCFake()
    c_calls.storage_descriptor = STORAGE_DESCRIPTOR_OPTICAL_DRIVE[:8]
    with pytest.raises(DriveConnectError) as error_info:
        # It raises, so there is no result to use.
        _ = describe_drive(drive_name="E:", c_calls=c_calls)
    assert error_info.value.reason is DriveConnectReason.DESCRIPTION_INVALID
    assert error_info.value.report == (
        "Windows drive description is 8 bytes (at least 32 bytes required)"
    )
