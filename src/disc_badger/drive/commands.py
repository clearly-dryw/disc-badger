# SPDX-License-Identifier: GPL-3.0-or-later
"""Every command Disc Badger may send to a drive, and the allowlist.

The commands are SCSI commands. `Drive._send` calls `check_allowed` on every
command; anything the allowlist refuses never reaches the drive. Each family of
commands sharing an opcode is an `Opcode` subclass holding its rule; the
functions building its commands follow it.
"""

# Everything that can reach a drive is in this file, to be reviewed in one
# place. A wrong command can do lasting harm: leave a drive stuck until it is
# unplugged, lock its tray, change settings it keeps, or rewrite its firmware.
# One opcode can do both safe and harmful things (1Eh unlocks or locks the
# tray), so each has a rule allowing only the forms Disc Badger needs. A correct
# caller never breaks a rule; the check stops bugs, such as a command built from
# a bad value read from a disc.
#
# A comment above each family gives its layout and the draft and section it
# comes from.

from dataclasses import dataclass
from typing import ClassVar, override

from disc_badger.disc import SECTOR_SIZE_BYTES

################################################################################
# The allowlist
################################################################################


@dataclass(frozen=True)
class DriveCommand:
    """One command for a drive, how long to wait, and how much data returns.

    Attributes:
        cdb: The CDB, the command as the drive receives it.
        timeout_s: How long to wait for the drive to answer.
        data_in_size_bytes: How many bytes the drive sends back, at most; 0 when
            it sends none.
    """

    cdb: bytes
    # Timeouts are generous: a drive spinning up a disc it struggles to read can
    # take many seconds to answer.
    timeout_s: int
    data_in_size_bytes: int = 0


class Opcode:
    """A family of commands sharing one opcode, and the rule they must pass.

    Defining a subclass adds its family to `ALLOWLIST`. A subclass sets `opcode`
    and defines `allows` and `data_in_size_bytes`; a comment above it gives the
    command layout and the draft and section it comes from. Its commands follow
    the class.

    Attributes:
        opcode: The first byte of every CDB in the family.
    """

    # A family is only added once it is needed and understood (see the comments
    # at the top of this file). Its rule checks the CDB's length and every byte:
    # a field with a documented reason to vary, such as "answer at once", is
    # checked against its allowed values, and every other byte must be what Disc
    # Badger sends, usually zero. Reserved and vendor-specific bits may mean
    # anything to a drive's firmware, so they are never left unchecked. A family
    # names the bits its rule and commands use. Each of its commands is built by
    # a module-level function named `make_...`, even one that never varies, so
    # every command is made the same way.

    opcode: ClassVar[int]

    def __init_subclass__(cls) -> None:
        """Check the new family is complete, then add it to `ALLOWLIST`.

        Raises:
            TypeError: If it doesn't set `opcode` or define `allows` and
                `data_in_size_bytes`, or reuses an opcode.
        """
        # Check the family.
        super().__init_subclass__()
        name = cls.__name__
        if "opcode" not in vars(cls):
            raise TypeError(f"{name} doesn't set its opcode")
        if "allows" not in vars(cls):
            raise TypeError(f"{name} doesn't define its allows rule")
        if "data_in_size_bytes" not in vars(cls):
            raise TypeError(f"{name} doesn't say how much data it receives")
        if cls.opcode in ALLOWLIST:
            other = ALLOWLIST[cls.opcode].__name__
            message = f"{name} reuses opcode {cls.opcode:02x} of {other}"
            raise TypeError(message)

        # Add it to the allowlist.
        ALLOWLIST[cls.opcode] = cls

    @classmethod
    def allows(cls, cdb: bytes) -> bool:
        """Return whether this CDB may be sent; every subclass replaces it.

        Args:
            cdb: The CDB to check, of any length.

        Returns:
            Whether the CDB may be sent.
        """
        raise NotImplementedError

    @classmethod
    def data_in_size_bytes(cls, cdb: bytes) -> int:
        """Return how many bytes this allowed CDB asks the drive to send back.

        Every subclass replaces it, returning 0 if its commands receive no data.

        Args:
            cdb: A CDB that `allows` accepts.
        """
        # A family's CDB says how much data the drive may send, and its
        # DriveCommand how much room there is for it; check_allowed refuses a
        # command where the two differ.
        raise NotImplementedError


ALLOWLIST: dict[int, type[Opcode]] = {}
"""Every opcode Disc Badger may send, and its family.

Defining an `Opcode` subclass adds its family; don't add to it directly.
"""


class CommandNotAllowedError(Exception):
    """A command that isn't on the allowlist; it is never sent."""


def check_allowed(command: DriveCommand) -> None:
    """Check that the allowlist allows a command.

    Args:
        command: The command to check.

    Raises:
        CommandNotAllowedError: If the allowlist refuses it; the message says
            why.
    """
    cdb = command.cdb
    if not cdb:
        reason = "it is empty"
    elif (family := ALLOWLIST.get(cdb[0])) is None:
        reason = f"opcode {cdb[0]:02x} has no Opcode class"
    elif not family.allows(cdb):
        reason = f"it breaks the rule of {family.__name__}"
    elif (expected := family.data_in_size_bytes(cdb)) != (
        command.data_in_size_bytes
    ):
        reason = (
            f"it has room for {command.data_in_size_bytes} bytes back, but "
            f"the CDB asks for {expected}"
        )
    else:
        return
    raise CommandNotAllowedError(f"CDB [{cdb.hex(' ')}] not sent ({reason})")


################################################################################
# Command families, each followed by its commands
################################################################################


# All of the standard INQUIRY data SPC-3 defines (table 81); what follows is
# vendor specific.
_INQUIRY_SIZE_BYTES = 96


# The CDB, from SPC-3 section 6.4.1, table 80::
#
#     byte 0     OPERATION CODE (12h)
#     byte 1     bits 7-2: reserved
#                bit 1: obsolete
#                bit 0: EVPD (0: the standard INQUIRY data; 1: a vital product
#                       data page instead)
#     byte 2     PAGE CODE (which vital product data page)
#     bytes 3-4  ALLOCATION LENGTH (the most bytes to send back)
#     byte 5     CONTROL
class OpcodeInquiry(Opcode):
    """INQUIRY (12h): asks the device what it is.

    Its type (an optical drive is 05h), maker, model, and firmware version.
    Operating systems send it to every device they find.
    """

    opcode = 0x12
    LENGTH = 6

    @override
    @classmethod
    def allows(cls, cdb: bytes) -> bool:
        """Allow asking for the standard INQUIRY data only, up to 255 bytes.

        Never ask for a vital product data page, which can hold the drive's
        serial number.

        Args:
            cdb: The CDB to check, of any length.

        Returns:
            Whether the CDB may be sent.
        """
        # EVPD = 0 and Page Code 0. Allocation Length at most 255, so byte 3 is
        # 0. Every other byte is 0.
        return (
            len(cdb) == cls.LENGTH
            and cdb[0] == cls.opcode
            and cdb[1] == 0
            and cdb[2] == 0
            and cdb[3] == 0
            and cdb[5] == 0
        )

    @override
    @classmethod
    def data_in_size_bytes(cls, cdb: bytes) -> int:
        """Return the Allocation Length: the most bytes the drive sends back.

        Args:
            cdb: A CDB that `allows` accepts.
        """
        return int.from_bytes(cdb[3:5], byteorder="big")


def make_inquiry() -> DriveCommand:
    """Return the command asking the drive for its standard INQUIRY data."""
    return DriveCommand(
        cdb=bytes([OpcodeInquiry.opcode, 0, 0, 0, _INQUIRY_SIZE_BYTES, 0]),
        timeout_s=10,
        data_in_size_bytes=_INQUIRY_SIZE_BYTES,
    )


# The CDB, from MMC-5 section 6.14, table 339::
#
#     byte 0     Operation Code (1Eh)
#     bytes 1-3  reserved
#     byte 4     bits 7-2: reserved
#                bit 1: Persistent (0: act on the ordinary lock; 1: act on the
#                       separate persistent lock)
#                bit 0: Prevent (0: clear that lock; 1: set it)
#     byte 5     Control
class OpcodePreventAllowMediumRemoval(Opcode):
    """PREVENT ALLOW MEDIUM REMOVAL (1Eh): locks or unlocks the tray.

    While it's locked, the disc can't be removed and the drive's eject button
    does nothing. Burning software, for example, locks the tray while it writes
    a disc.
    """

    opcode = 0x1E
    LENGTH = 6

    @override
    @classmethod
    def allows(cls, cdb: bytes) -> bool:
        """Allow clearing the ordinary lock only.

        Never set either lock, or clear the persistent one (nothing needs to).

        Args:
            cdb: The CDB to check, of any length.

        Returns:
            Whether the CDB may be sent.
        """
        # Every byte after the opcode is 0: Persistent = 0 and Prevent = 0.
        return (
            len(cdb) == cls.LENGTH and cdb[0] == cls.opcode and not any(cdb[1:])
        )

    @override
    @classmethod
    def data_in_size_bytes(cls, cdb: bytes) -> int:
        """Return 0: these commands receive no data.

        Args:
            cdb: A CDB that `allows` accepts.
        """
        return 0


def make_unlock() -> DriveCommand:
    """Return the command unlocking a tray another program may have locked."""
    return DriveCommand(
        cdb=bytes([OpcodePreventAllowMediumRemoval.opcode, 0, 0, 0, 0, 0]),
        timeout_s=10,
    )


# The CDB, from MMC-5 section 6.40, table 625::
#
#     byte 0  Operation Code (1Bh)
#     byte 1  bits 7-1: reserved
#             bit 0: Immed (answer at once, before the action finishes)
#     byte 2  reserved
#     byte 3  bits 7-2: reserved
#             bits 1-0: Format-Layer Number (used with FL)
#     byte 4  bits 7-4: Power Conditions (0: leave the power state alone;
#                       otherwise LoEj and Start are ignored)
#             bit 3: reserved
#             bit 2: FL (switch a hybrid disc to the Format-Layer Number)
#             bit 1: LoEj (load or eject the disc)
#             bit 0: Start (with LoEj: 1 loads the disc, 0 ejects it; without
#                    LoEj: 1 spins the disc up, 0 stops it)
#     byte 5  Control
class OpcodeStartStopUnit(Opcode):
    """START STOP UNIT (1Bh): ejects or loads the disc, or spins it up or down.

    It can also change the drive's power state. Operating systems and players
    use it to eject a disc, and to stop it spinning when it isn't needed.
    """

    opcode = 0x1B
    LENGTH = 6
    LOEJ = 0b10

    @override
    @classmethod
    def allows(cls, cdb: bytes) -> bool:
        """Allow ejecting only, answering once the eject is done.

        Never load the disc, start or stop it, switch its layer, or change the
        power state.

        Args:
            cdb: The CDB to check, of any length.

        Returns:
            Whether the CDB may be sent.
        """
        # LoEj = 1; every other bit is 0, Immed, Start, FL, and Power Conditions
        # included.
        return (
            len(cdb) == cls.LENGTH
            and cdb[0] == cls.opcode
            and cdb[1] == 0
            and cdb[2] == 0
            and cdb[3] == 0
            and cdb[4] == cls.LOEJ
            and cdb[5] == 0
        )

    @override
    @classmethod
    def data_in_size_bytes(cls, cdb: bytes) -> int:
        """Return 0: these commands receive no data.

        Args:
            cdb: A CDB that `allows` accepts.
        """
        return 0


def make_eject() -> DriveCommand:
    """Return the command ejecting the disc, or the empty tray."""
    return DriveCommand(
        cdb=bytes(
            [OpcodeStartStopUnit.opcode, 0, 0, 0, OpcodeStartStopUnit.LOEJ, 0],
        ),
        timeout_s=30,
    )


# READ CAPACITY data is always 8 bytes (MMC-5 table 358).
READ_CAPACITY_SIZE_BYTES = 8


# The CDB, from MMC-5 section 6.19.2, table 357::
#
#     byte 0     Operation Code (25h)
#     byte 1     bits 7-1: reserved
#                bit 0: obsolete
#     bytes 2-5  Logical Block Address (not used by optical drives: 0)
#     bytes 6-7  reserved
#     byte 8     bits 7-1: reserved
#                bit 0: PMI (not used by optical drives: 0)
#     byte 9     Control
class OpcodeReadCapacity(Opcode):
    """READ CAPACITY (25h): asks how many sectors the disc has.

    The drive answers with the address of the disc's last sector and the size of
    its sectors.
    """

    opcode = 0x25
    LENGTH = 10

    @override
    @classmethod
    def allows(cls, cdb: bytes) -> bool:
        """Allow the one form optical drives use, with every field 0.

        Args:
            cdb: The CDB to check, of any length.

        Returns:
            Whether the CDB may be sent.
        """
        # Every byte after the opcode is 0, Logical Block Address and PMI
        # included, as MMC-5 requires.
        return (
            len(cdb) == cls.LENGTH and cdb[0] == cls.opcode and not any(cdb[1:])
        )

    @override
    @classmethod
    def data_in_size_bytes(cls, cdb: bytes) -> int:
        """Return the size of READ CAPACITY data, which is fixed.

        Args:
            cdb: A CDB that `allows` accepts.
        """
        return READ_CAPACITY_SIZE_BYTES


def make_read_capacity() -> DriveCommand:
    """Return the command asking for the disc's sector count and sector size."""
    return DriveCommand(
        cdb=bytes([OpcodeReadCapacity.opcode, 0, 0, 0, 0, 0, 0, 0, 0, 0]),
        timeout_s=10,
        data_in_size_bytes=READ_CAPACITY_SIZE_BYTES,
    )


# The most sectors one read asks for: 32 sectors (64 KiB), one Blu-ray
# error-correction block, the largest unit Disc Badger ever reads at once.
READ_MAX_SECTORS = 32

# How long to wait for a read. A drive retrying a sector it can't read can take
# a long time, often tens of seconds. A read given up on while the drive still
# retries can leave it refusing every read for many minutes, so wait well past
# that.
_READ_TIMEOUT_S = 120


# The CDB, from MMC-5 section 6.16.2, table 347, which misprints the opcode as
# 28h, READ (10)'s; the command tables, such as table 232, give A8h::
#
#     byte 0     Operation Code (A8h)
#     byte 1     bits 7-5: restricted for SBC-2 (SCSI Block Commands, for disks)
#                bit 4: DPO (disable page out: 0 for optical drives)
#                bit 3: FUA (force unit access: read the disc, not the drive's
#                       cache)
#                bit 2: reserved
#                bit 1: restricted for SBC-2
#                bit 0: obsolete
#     bytes 2-5  Starting Logical Block Address (the first sector to read)
#     bytes 6-9  Transfer Length (how many sectors to read)
#     byte 10    bit 7: Streaming (read for real-time playback)
#                bits 6-5: reserved
#                bits 4-0: restricted for SBC-2
#     byte 11    Control
class OpcodeRead12(Opcode):
    """READ (12) (A8h): reads sectors from the disc.

    Every read of the disc uses it, from the file system to the video.
    """

    opcode = 0xA8
    LENGTH = 12
    _TRANSFER_LENGTH_BYTES = slice(6, 10)

    @classmethod
    def _parse_transfer_length(cls, cdb: bytes) -> int:
        """Return how many sectors the CDB asks for.

        Args:
            cdb: A CDB of this family.
        """
        return int.from_bytes(cdb[cls._TRANSFER_LENGTH_BYTES], byteorder="big")

    @override
    @classmethod
    def allows(cls, cdb: bytes) -> bool:
        """Allow reading 1 to READ_MAX_SECTORS sectors, from any address.

        Never set DPO, FUA, or Streaming, or any other bit.

        Args:
            cdb: The CDB to check, of any length.

        Returns:
            Whether the CDB may be sent.
        """
        # Starting Logical Block Address may be any. Transfer Length is 1 to
        # READ_MAX_SECTORS. Every other byte is 0.
        return (
            len(cdb) == cls.LENGTH
            and cdb[0] == cls.opcode
            and cdb[1] == 0
            and 1 <= cls._parse_transfer_length(cdb) <= READ_MAX_SECTORS
            and cdb[10] == 0
            and cdb[11] == 0
        )

    @override
    @classmethod
    def data_in_size_bytes(cls, cdb: bytes) -> int:
        """Return the Transfer Length in bytes: the sectors' size.

        Args:
            cdb: A CDB that `allows` accepts.
        """
        return cls._parse_transfer_length(cdb) * SECTOR_SIZE_BYTES


def make_read(
    lba: int,
    sector_count: int,
) -> DriveCommand:
    """Return the command reading `sector_count` sectors, from address `lba`.

    Args:
        lba: The first sector's address, from 0 to `2**32 - 1`.
        sector_count: How many sectors to read, 1 to `READ_MAX_SECTORS`, as the
            allowlist allows.
    """
    return DriveCommand(
        cdb=bytes(
            [
                OpcodeRead12.opcode,
                0,
                *lba.to_bytes(length=4, byteorder="big"),
                *sector_count.to_bytes(length=4, byteorder="big"),
                0,
                0,
            ],
        ),
        timeout_s=_READ_TIMEOUT_S,
        data_in_size_bytes=sector_count * SECTOR_SIZE_BYTES,
    )
