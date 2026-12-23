# SPDX-License-Identifier: GPL-3.0-or-later

import inspect

import pytest

from disc_badger.drive import commands
from disc_badger.drive.commands import (
    ALLOWLIST,
    CommandNotAllowedError,
    DriveCommand,
    Opcode,
    OpcodeInquiry,
    OpcodePreventAllowMediumRemoval,
    OpcodeRead12,
    OpcodeReadCapacity,
    OpcodeStartStopUnit,
)

# Every command whose `make_...` function takes no arguments, and a read: reads
# are built for each address.
EVERY_COMMAND = [
    *[
        make()
        for name, make in vars(commands).items()
        if name.startswith("make_")
        and inspect.signature(make).return_annotation is DriveCommand
        and not inspect.signature(make).parameters
    ],
    commands.make_read(lba=16, sector_count=2),
]

OPCODE_COUNT = 256  # an opcode is one byte

# The read timeout, restated so a wrong value in the module can't pass
# unnoticed.
READ_TIMEOUT_S = 120

INQUIRY_RULE = "breaks the rule of OpcodeInquiry"
UNLOCK_RULE = "breaks the rule of OpcodePreventAllowMediumRemoval"
EJECT_RULE = "breaks the rule of OpcodeStartStopUnit"
CAPACITY_RULE = "breaks the rule of OpcodeReadCapacity"
READ_RULE = "breaks the rule of OpcodeRead12"


def _any_rule(
    _cls: type[Opcode],
    cdb: bytes,
) -> bool:
    """Serve as a family's rule; it never runs in these tests.

    Args:
        cdb: The CDB to check.

    Returns:
        Whether the CDB isn't empty.
    """
    return len(cdb) > 0


def _no_data(
    _cls: type[Opcode],
    _cdb: bytes,
) -> int:
    """Serve as a family's data size; it never runs in these tests.

    Returns:
        0, for no data.
    """
    return 0


def test_every_family_is_on_the_allowlist() -> None:
    expected = {
        0x12: OpcodeInquiry,
        0x1E: OpcodePreventAllowMediumRemoval,
        0x1B: OpcodeStartStopUnit,
        0x25: OpcodeReadCapacity,
        0xA8: OpcodeRead12,
    }
    assert expected == ALLOWLIST


def test_every_family_has_a_command_to_test() -> None:
    # The tests that run every command through the allowlist check only the
    # families with a command in `EVERY_COMMAND`. A family whose `make_...`
    # functions all take arguments needs a command added there by hand.
    tested = {ALLOWLIST[command.cdb[0]] for command in EVERY_COMMAND}
    assert tested == set(ALLOWLIST.values())


@pytest.mark.parametrize("command", EVERY_COMMAND)
def test_every_command_passes_its_familys_rule(command: DriveCommand) -> None:
    commands.check_allowed(command)


@pytest.mark.parametrize(
    ("cdb", "reason"),
    [
        ("12 01 80 00 FF 00", INQUIRY_RULE),  # the serial number page
        ("12 01 00 00 60 00", INQUIRY_RULE),  # a vital product data page
        ("12 02 00 00 60 00", INQUIRY_RULE),  # the obsolete bit in byte 1
        ("12 00 80 00 60 00", INQUIRY_RULE),  # a page code without EVPD
        ("12 00 00 01 00 00", INQUIRY_RULE),  # more than 255 bytes
        ("12 00 00 00 60 80", INQUIRY_RULE),  # a vendor bit in Control
        ("12 00 00 00 60", INQUIRY_RULE),  # too short
        ("1E 00 00 00 01 00", UNLOCK_RULE),  # lock the tray
        ("1E 00 00 00 03 00", UNLOCK_RULE),  # set the persistent lock
        ("1E 00 00 00 02 00", UNLOCK_RULE),  # clear it (nothing needs to)
        ("1E 00", UNLOCK_RULE),  # too short
        ("1E 01 00 00 00 00", UNLOCK_RULE),  # a reserved byte set
        ("1E 00 00 00 04 00", UNLOCK_RULE),  # a reserved bit in byte 4
        ("1E 00 00 00 00 80", UNLOCK_RULE),  # a vendor bit in the control byte
        ("1B 00 00 00 00 00", EJECT_RULE),  # stop the disc
        ("1B 00 00 00 01 00", EJECT_RULE),  # start the disc
        ("1B 00 00 00 03 00", EJECT_RULE),  # load the disc
        ("1B 00 00 01 07 00", EJECT_RULE),  # switch a hybrid disc's layer
        ("1B 00 00 00 32 00", EJECT_RULE),  # eject and change power state
        ("1B 00 00 00 10 00", EJECT_RULE),  # a reserved power condition, 1h
        ("1B 00 00 00 30 00", EJECT_RULE),  # standby
        ("1B 00 00 00 13 00", EJECT_RULE),  # load, power condition 1h
        ("1B 01 00 00 02 00", EJECT_RULE),  # eject, answering at once
        ("1B 02 00 00 02 00", EJECT_RULE),  # eject, a reserved bit in byte 1
        ("1B 00 01 00 02 00", EJECT_RULE),  # eject, reserved byte 2 set
        ("1B 00 00 01 02 00", EJECT_RULE),  # eject, a Format-layer Number
        ("1B 00 00 00 0A 00", EJECT_RULE),  # eject, reserved bit 3 of byte 4
        ("1B 00 00 00 02 80", EJECT_RULE),  # eject, a vendor bit in Control
        ("25 01 00 00 00 00 00 00 00 00", CAPACITY_RULE),  # the obsolete bit
        ("25 00 00 00 00 01 00 00 00 00", CAPACITY_RULE),  # an address
        ("25 00 00 00 00 00 01 00 00 00", CAPACITY_RULE),  # a reserved byte set
        ("25 00 00 00 00 00 00 00 01 00", CAPACITY_RULE),  # PMI
        ("25 00 00 00 00 00 00 00 00 80", CAPACITY_RULE),  # a vendor bit
        ("25 00 00 00 00 00", CAPACITY_RULE),  # too short
        ("A8 00 00 00 00 10 00 00 00 00 00 00", READ_RULE),  # no sectors
        ("A8 00 00 00 00 10 00 00 00 21 00 00", READ_RULE),  # 33 sectors
        ("A8 00 00 00 00 10 00 01 00 01 00 00", READ_RULE),  # 65,537 sectors
        ("A8 08 00 00 00 10 00 00 00 01 00 00", READ_RULE),  # FUA
        ("A8 10 00 00 00 10 00 00 00 01 00 00", READ_RULE),  # DPO
        ("A8 01 00 00 00 10 00 00 00 01 00 00", READ_RULE),  # the obsolete bit
        ("A8 00 00 00 00 10 00 00 00 01 80 00", READ_RULE),  # Streaming
        ("A8 00 00 00 00 10 00 00 00 01 01 00", READ_RULE),  # a restricted bit
        ("A8 00 00 00 00 10 00 00 00 01 00 80", READ_RULE),  # a vendor bit
        ("A8 00 00 00 00 10 00 00 00 01", READ_RULE),  # too short
        ("3B 05 00 00 00 00 00 00 00 00", "opcode 3b has no Opcode class"),
        ("", "it is empty"),
    ],
)
def test_other_commands_are_refused(
    cdb: str,
    reason: str,
) -> None:
    command = DriveCommand(cdb=bytes.fromhex(cdb), timeout_s=10)
    with pytest.raises(CommandNotAllowedError, match=reason):
        commands.check_allowed(command)


@pytest.mark.parametrize(
    "opcode",
    [opcode for opcode in range(OPCODE_COUNT) if opcode not in ALLOWLIST],
)
def test_no_other_opcode_is_allowed(opcode: int) -> None:
    command = DriveCommand(cdb=bytes([opcode, 0, 0, 0, 0, 0]), timeout_s=10)
    with pytest.raises(CommandNotAllowedError, match="has no Opcode class"):
        commands.check_allowed(command)


@pytest.mark.parametrize("command", EVERY_COMMAND)
def test_each_rule_checks_the_opcode_too(command: DriveCommand) -> None:
    # check_allowed picks the family by opcode, but a rule asked on its own must
    # still refuse another family's command.
    family = ALLOWLIST[command.cdb[0]]
    for opcode in range(OPCODE_COUNT):
        if opcode != family.opcode:
            assert not family.allows(bytes([opcode]) + command.cdb[1:])


def test_a_read_puts_the_address_and_count_in_order() -> None:
    # Written out, so a wrong layout can't pass unnoticed: the address in bytes
    # 2 to 5 and the count in bytes 6 to 9, most significant byte first.
    read = commands.make_read(lba=0x01020304, sector_count=32)
    assert read.cdb == bytes.fromhex("A8 00 01 02 03 04 00 00 00 20 00 00")
    assert read.data_in_size_bytes == 32 * 2048
    assert read.timeout_s == READ_TIMEOUT_S


@pytest.mark.parametrize(
    ("lba", "sector_count"),
    [(0, 1), (0xFFFFFFFF, 1), (16, 32)],
    ids=["first sector", "last address", "most sectors"],
)
def test_reads_within_the_rule_are_allowed(
    lba: int,
    sector_count: int,
) -> None:
    commands.check_allowed(
        commands.make_read(lba=lba, sector_count=sector_count),
    )


def test_the_timeout_doesnt_affect_the_allowlist() -> None:
    longer = DriveCommand(cdb=commands.make_eject().cdb, timeout_s=60)
    commands.check_allowed(longer)


def test_inquiry_may_ask_for_less_data() -> None:
    # 36 bytes: the standard data up to the product revision.
    shorter = DriveCommand(
        cdb=bytes.fromhex("12 00 00 00 24 00"),
        timeout_s=10,
        data_in_size_bytes=36,
    )
    commands.check_allowed(shorter)


@pytest.mark.parametrize(
    ("command", "reason"),
    [
        (
            DriveCommand(
                cdb=commands.make_inquiry().cdb,
                timeout_s=10,
                data_in_size_bytes=95,
            ),
            "has room for 95 bytes back, but the CDB asks for 96",
        ),
        (
            DriveCommand(
                cdb=commands.make_eject().cdb,
                timeout_s=30,
                data_in_size_bytes=8,
            ),
            "has room for 8 bytes back, but the CDB asks for 0",
        ),
        (  # 2 sectors are 4,096 bytes
            DriveCommand(
                cdb=commands.make_read(lba=16, sector_count=2).cdb,
                timeout_s=120,
                data_in_size_bytes=2048,
            ),
            "has room for 2048 bytes back, but the CDB asks for 4096",
        ),
    ],
)
def test_a_command_must_have_room_for_exactly_the_data_it_asks_for(
    command: DriveCommand,
    reason: str,
) -> None:
    with pytest.raises(CommandNotAllowedError, match=reason):
        commands.check_allowed(command)


# An incomplete family is refused when it is defined, before it is added to the
# allowlist, so these test classes leave ALLOWLIST as it was. type() defines
# each class, as a class statement would.


def test_a_family_must_set_its_opcode() -> None:
    contents = {
        "allows": classmethod(_any_rule),
        "data_in_size_bytes": classmethod(_no_data),
    }
    with pytest.raises(TypeError, match="doesn't set its opcode"):
        # It raises, so there is no result to use.
        _ = type("NoOpcode", (Opcode,), contents)


def test_a_family_must_define_its_rule() -> None:
    contents = {"opcode": 0x00, "data_in_size_bytes": classmethod(_no_data)}
    with pytest.raises(TypeError, match="doesn't define its allows rule"):
        # It raises, so there is no result to use.
        _ = type("NoRule", (Opcode,), contents)


def test_a_family_must_say_how_much_data_it_receives() -> None:
    contents = {"opcode": 0x00, "allows": classmethod(_any_rule)}
    with pytest.raises(TypeError, match="doesn't say how much data"):
        # It raises, so there is no result to use.
        _ = type("NoDataSize", (Opcode,), contents)


def test_a_family_cant_reuse_an_opcode() -> None:
    contents = {
        "opcode": 0x1B,
        "allows": classmethod(_any_rule),
        "data_in_size_bytes": classmethod(_no_data),
    }
    with pytest.raises(TypeError, match="reuses opcode 1b of OpcodeStartStop"):
        # It raises, so there is no result to use.
        _ = type("Again", (Opcode,), contents)
