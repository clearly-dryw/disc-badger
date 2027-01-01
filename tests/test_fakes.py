# SPDX-License-Identifier: GPL-3.0-or-later
import pytest

from disc_badger.disc import (
    SECTOR_SIZE_BYTES,
    DiscUnsupportedError,
    UnreadError,
)
from disc_badger.disc.sector_source import SectorRange
from disc_badger.drive.commands import make_eject, make_inquiry
from disc_badger.drive.inquiry import (
    InquiryData,
    PeripheralDeviceType,
    PeripheralQualifier,
)
from tests.fakes import (
    GOOD,
    OPTICAL_DRIVE,
    PARTITION_SECTOR_COUNT,
    ROOT_BLOCK,
    FileSourceFake,
    SectorSourceFake,
    TransportFake,
    make_inquiry_answer,
    make_udf_sectors_with_files,
)

# Commands to send, built once for every test.
INQUIRY = make_inquiry()
EJECT = make_eject()


def test_transport_fake_answers_inquiry_as_an_optical_drive() -> None:
    fake = TransportFake()  # no answers in its list
    assert fake.send(INQUIRY) == OPTICAL_DRIVE
    assert fake.send(INQUIRY) == OPTICAL_DRIVE  # it isn't used up
    assert fake.sent == [(INQUIRY.cdb, INQUIRY.timeout_s)] * 2


def test_make_inquiry_answer_sets_the_type_and_qualifier() -> None:
    answer = make_inquiry_answer(
        device_type=PeripheralDeviceType.PRINTER,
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


@pytest.mark.parametrize(
    ("files", "message"),
    [
        ({"A": b"", "A/B": b""}, r"^'A/B' is inside a file$"),
        ({"A/B": b"", "A": b""}, r"^'A' is a directory$"),
        ({"A/X": b"", "a/Y": b""}, r"^'a/Y' gives 'a' in another case$"),
    ],
    ids=["inside a file", "a directory", "another case"],
)
def test_file_source_fake_refuses_files_no_disc_could_hold(
    files: dict[str, bytes],
    message: str,
) -> None:
    with pytest.raises(AssertionError, match=message):
        # It raises, so there is no result to use.
        _ = FileSourceFake(files)


def test_file_source_fake_refuses_a_path_with_dot_names() -> None:
    with pytest.raises(ValueError, match=r"^the path 'A/\./B' holds '\.'$"):
        # It raises, so there is no result to use.
        _ = FileSourceFake({"A/./B": b""})


def test_file_source_fake_raises_the_errors_given() -> None:
    # The error is raised for the path given and those under it, in any case,
    # and for no other path.
    error = UnreadError(lba=1)
    fake = FileSourceFake(
        files={"A/B": b"B", "C": b"C"},
        errors={"A": error},
    )
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = fake.read_file("a/b")
    assert error_info.value is error
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = fake.is_directory("A")
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = fake.read_file_range(path="a/b", offset=0, size_bytes=0)
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = fake.read_file_sectors("a/b")
    assert fake.list_directory("") == ("A", "C")
    assert fake.read_file("C") == b"C"


def test_file_source_fake_records_the_reads_made() -> None:
    fake = FileSourceFake(files={"A": bytes(SECTOR_SIZE_BYTES)})
    fake.prefetch_files(["A", "B"])
    # The results aren't needed: only the record of the calls is checked.
    _ = fake.read_file_size_bytes("A")
    _ = fake.read_file("A")
    _ = fake.read_file_range(path="A", offset=0, size_bytes=1)
    _ = fake.read_file_sectors("A")
    assert fake.calls == [
        ("prefetch_files", "A"),
        ("prefetch_files", "B"),
        ("read_file_size_bytes", "A"),
        ("read_file", "A"),
        ("read_file_range", "A"),
        ("read_file_sectors", "A"),
    ]


def test_file_source_fake_raises_the_sector_errors_given() -> None:
    # Only a read including the sector raises.
    error = UnreadError(lba=1)
    data = bytes(3 * SECTOR_SIZE_BYTES)
    fake = FileSourceFake(files={"A": data}, sector_errors={("a", 1): error})
    first = fake.read_file_range(
        path="A",
        offset=0,
        size_bytes=SECTOR_SIZE_BYTES,
    )
    assert first == data[:SECTOR_SIZE_BYTES]
    last = fake.read_file_range(
        path="A",
        offset=2 * SECTOR_SIZE_BYTES,
        size_bytes=SECTOR_SIZE_BYTES,
    )
    assert last == data[2 * SECTOR_SIZE_BYTES :]
    empty = fake.read_file_range(
        path="A",
        offset=SECTOR_SIZE_BYTES + 1,
        size_bytes=0,
    )
    assert empty == b""
    with pytest.raises(UnreadError) as error_info:
        # It raises, so there is no result to use.
        _ = fake.read_file_range(
            path="A",
            offset=SECTOR_SIZE_BYTES - 1,
            size_bytes=2,
        )
    assert error_info.value is error
    with pytest.raises(UnreadError):
        # It raises, so there is no result to use.
        _ = fake.read_file("A")
    assert fake.read_file_size_bytes("A") == len(data)


@pytest.mark.parametrize("path", ["B", "D"], ids=["missing", "a directory"])
def test_file_source_fake_refuses_a_sector_error_for_a_missing_file(
    path: str,
) -> None:
    with pytest.raises(AssertionError, match=rf"^no file '{path}' for its"):
        # It raises, so there is no result to use.
        _ = FileSourceFake(
            files={"A": b"", "D/E": b""},
            sector_errors={(path, 0): UnreadError(lba=1)},
        )


def test_file_source_fake_lays_out_files_back_to_back() -> None:
    # A file whose runs are given keeps its place in the layout of the rest. Its
    # path is given in another case, which finds it all the same.
    given = (SectorRange(first_lba=100, sector_count=1),)
    fake = FileSourceFake(
        files={
            "A": bytes(2 * SECTOR_SIZE_BYTES),
            "B": b"B",
            "C": b"",
            "D": b"D",
        },
        file_sectors={"b": given},
    )
    assert fake.read_file_sectors("A") == (
        SectorRange(first_lba=0, sector_count=2),
    )
    assert fake.read_file_sectors("B") == given
    assert fake.read_file_sectors("C") == ()
    assert fake.read_file_sectors("D") == (
        SectorRange(first_lba=3, sector_count=1),
    )


def test_file_source_fake_raises_the_file_sectors_errors_given() -> None:
    # Only finding the file's sectors raises the error: the file is there, and
    # its data can be read.
    unsupported = DiscUnsupportedError("FAKE")
    fake = FileSourceFake(
        files={"A": b"A"},
        file_sectors_errors={"a": unsupported},
    )
    assert fake.read_file_size_bytes("A") == 1
    assert fake.read_file("A") == b"A"
    with pytest.raises(DiscUnsupportedError) as error_info:
        # It raises, so there is no result to use.
        _ = fake.read_file_sectors("A")
    assert error_info.value is unsupported


@pytest.mark.parametrize("path", ["B", "D"], ids=["missing", "a directory"])
def test_file_source_fake_refuses_sectors_for_a_missing_file(
    path: str,
) -> None:
    with pytest.raises(AssertionError, match=rf"^no file '{path}' for its"):
        # It raises, so there is no result to use.
        _ = FileSourceFake(
            files={"A": b"", "D/E": b""},
            file_sectors={path: ()},
        )


@pytest.mark.parametrize("path", ["B", "D"], ids=["missing", "a directory"])
def test_file_source_fake_refuses_a_sectors_error_for_a_missing_file(
    path: str,
) -> None:
    with pytest.raises(
        AssertionError,
        match=rf"^no file '{path}' for its sectors' error$",
    ):
        # It raises, so there is no result to use.
        _ = FileSourceFake(
            files={"A": b"", "D/E": b""},
            file_sectors_errors={path: DiscUnsupportedError("FAKE")},
        )


def test_file_source_fake_refuses_an_error_for_a_missing_path() -> None:
    with pytest.raises(AssertionError, match=r"^no file or directory 'B' for"):
        # It raises, so there is no result to use.
        _ = FileSourceFake(files={"A": b""}, errors={"B": UnreadError(lba=1)})


def test_make_udf_sectors_with_files_refuses_files_that_dont_fit() -> None:
    # Each FID naming a file here takes 44 bytes, and a File Entry has room for
    # a few dozen.
    with pytest.raises(
        AssertionError,
        match=r"^the directory '/' has too many files for its File Entry$",
    ):
        # It raises, so there is no result to use.
        _ = make_udf_sectors_with_files(
            {f"F{index:02}": b"" for index in range(60)},
        )

    # A's File Entry follows the root directory's, and its data fills as many
    # blocks as the partition has.
    first_free_block = ROOT_BLOCK + 2 + PARTITION_SECTOR_COUNT
    with pytest.raises(
        AssertionError,
        match=rf"^the files need {first_free_block} blocks, more than the "
        rf"partition's {PARTITION_SECTOR_COUNT}$",
    ):
        # It raises, so there is no result to use.
        _ = make_udf_sectors_with_files(
            {"A": bytes(PARTITION_SECTOR_COUNT * SECTOR_SIZE_BYTES)},
        )
