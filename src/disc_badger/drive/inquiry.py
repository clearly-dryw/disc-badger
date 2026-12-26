# SPDX-License-Identifier: GPL-3.0-or-later
"""INQUIRY data: what a device says it is."""

# The layout of standard INQUIRY data, from SPC-3 section 6.4.2, table 81::
#
#     byte 0       bits 7-5: PERIPHERAL QUALIFIER
#                  bits 4-0: PERIPHERAL DEVICE TYPE
#     byte 1       bit 7: RMB (removable medium)
#                  bits 6-0: reserved
#     byte 2       VERSION (of SPC the device follows)
#     byte 3       bits 7-6: obsolete
#                  bit 5: NORMACA (supports ACA, a way of handling errors)
#                  bit 4: HISUP (numbers its logical units hierarchically)
#                  bits 3-0: RESPONSE DATA FORMAT (2: this layout)
#     byte 4       ADDITIONAL LENGTH (n - 4)
#     byte 5       bit 7: SCCS (has a storage array controller)
#                  bit 6: ACC (has an access controls coordinator)
#                  bits 5-4: TPGS (target port group support)
#                  bit 3: 3PC (supports third-party copy)
#                  bits 2-1: reserved
#                  bit 0: PROTECT (supports protection information)
#     byte 6       bit 7: BQUE (with CMDQUE: the command queuing supported)
#                  bit 6: ENCSERV (has enclosure services)
#                  bit 5: VS (vendor specific)
#                  bit 4: MULTIP (has two or more ports)
#                  bit 3: MCHNGR (controls an attached medium changer)
#                  bits 2-1: obsolete
#                  bit 0: ADDR16 (parallel SCSI: 16-bit addresses)
#     byte 7       bits 7-6: obsolete
#                  bit 5: WBUS16 (parallel SCSI: 16-bit transfers)
#                  bit 4: SYNC (parallel SCSI: synchronous transfers)
#                  bit 3: LINKED (supports linked commands)
#                  bit 2: obsolete
#                  bit 1: CMDQUE (with BQUE: the command queuing supported)
#                  bit 0: VS (vendor specific)
#     bytes 8-15   T10 VENDOR IDENTIFICATION
#     bytes 16-31  PRODUCT IDENTIFICATION
#     bytes 32-35  PRODUCT REVISION LEVEL
#     bytes 36-55  vendor specific
#     byte 56      bits 7-4: reserved
#                  bits 3-2: CLOCKING (parallel SCSI: clocking supported)
#                  bit 1: QAS (parallel SCSI: quick arbitration and selection)
#                  bit 0: IUS (parallel SCSI: information unit transfers)
#     byte 57      reserved
#     bytes 58-73  VERSION DESCRIPTOR 1 to 8 (standards it follows)
#     bytes 74-95  reserved
#     bytes 96-n   vendor specific

from dataclasses import dataclass
from enum import IntEnum, unique
from typing import Self

from disc_badger.drive.safe_text import make_safe_text

# Byte 0 holds the peripheral qualifier in its top 3 bits and the peripheral
# device type in its low 5. Byte 4 gives the number of bytes after it.
_QUALIFIER_SHIFT = 5
_DEVICE_TYPE_MASK = 0x1F
_LENGTH_BYTE = 4
_HEADER_SIZE_BYTES = 5

# Standard INQUIRY data "shall contain at least 36 bytes" (section 6.4.2),
# enough for every field below.
_MIN_SIZE_BYTES = 36

# Where the text fields are: the vendor, the product, and its revision. SPC-3
# allows only printable ASCII in them, perhaps ended by nulls (section 4.4.1).
_VENDOR_BYTES = slice(8, 16)
_PRODUCT_BYTES = slice(16, 32)
_REVISION_BYTES = slice(32, 36)


# The values are from table 82. 010b is reserved.
@unique
class PeripheralQualifier(IntEnum):
    """Whether a device is there."""

    CONNECTED = 0b000
    NOT_CONNECTED = 0b001
    NOT_SUPPORTED = 0b011


# What each qualifier means, in plain words. 100b to 111b are vendor specific.
_PERIPHERAL_QUALIFIER_MEANINGS: dict[int, str] = {
    PeripheralQualifier.CONNECTED: "connected",
    PeripheralQualifier.NOT_CONNECTED: "not connected",
    PeripheralQualifier.NOT_SUPPORTED: "no device can be connected here",
}
_VENDOR_SPECIFIC_QUALIFIERS = range(0b100, 0b1000)


# The values are from table 83. 13h to 1Dh are reserved.
@unique
class PeripheralDeviceType(IntEnum):
    """What kind of device it is."""

    DIRECT_ACCESS_BLOCK = 0x00
    SEQUENTIAL_ACCESS = 0x01
    PRINTER = 0x02
    PROCESSOR = 0x03
    WRITE_ONCE = 0x04
    CD_DVD = 0x05
    SCANNER = 0x06
    OPTICAL_MEMORY = 0x07
    MEDIUM_CHANGER = 0x08
    COMMUNICATIONS = 0x09
    OBSOLETE_0A = 0x0A
    OBSOLETE_0B = 0x0B
    STORAGE_ARRAY_CONTROLLER = 0x0C
    ENCLOSURE_SERVICES = 0x0D
    SIMPLIFIED_DIRECT_ACCESS = 0x0E
    OPTICAL_CARD_READER_WRITER = 0x0F
    BRIDGE_CONTROLLER_COMMANDS = 0x10
    OBJECT_BASED_STORAGE = 0x11
    AUTOMATION_DRIVE_INTERFACE = 0x12
    WELL_KNOWN_LOGICAL_UNIT = 0x1E
    UNKNOWN = 0x1F


# What each device type means: SPC-3's own description, in lower case, with its
# examples after "such as".
_PERIPHERAL_DEVICE_TYPE_MEANINGS: dict[int, str] = {
    PeripheralDeviceType.DIRECT_ACCESS_BLOCK: (
        "direct access block device, such as a magnetic disk"
    ),
    PeripheralDeviceType.SEQUENTIAL_ACCESS: (
        "sequential-access device, such as a magnetic tape"
    ),
    PeripheralDeviceType.PRINTER: "printer device",
    PeripheralDeviceType.PROCESSOR: "processor device",
    PeripheralDeviceType.WRITE_ONCE: (
        "write-once device, such as some optical disks"
    ),
    PeripheralDeviceType.CD_DVD: "CD/DVD device",
    PeripheralDeviceType.SCANNER: "scanner device (obsolete)",
    PeripheralDeviceType.OPTICAL_MEMORY: (
        "optical memory device, such as some optical disks"
    ),
    PeripheralDeviceType.MEDIUM_CHANGER: (
        "medium changer device, such as a jukebox"
    ),
    PeripheralDeviceType.COMMUNICATIONS: "communications device (obsolete)",
    PeripheralDeviceType.OBSOLETE_0A: "obsolete",
    PeripheralDeviceType.OBSOLETE_0B: "obsolete",
    PeripheralDeviceType.STORAGE_ARRAY_CONTROLLER: (
        "storage array controller device, such as RAID"
    ),
    PeripheralDeviceType.ENCLOSURE_SERVICES: "enclosure services device",
    PeripheralDeviceType.SIMPLIFIED_DIRECT_ACCESS: (
        "simplified direct-access device, such as a magnetic disk"
    ),
    PeripheralDeviceType.OPTICAL_CARD_READER_WRITER: (
        "optical card reader/writer device"
    ),
    PeripheralDeviceType.BRIDGE_CONTROLLER_COMMANDS: (
        "bridge controller commands"
    ),
    PeripheralDeviceType.OBJECT_BASED_STORAGE: "object-based storage device",
    PeripheralDeviceType.AUTOMATION_DRIVE_INTERFACE: (
        "automation/drive interface"
    ),
    PeripheralDeviceType.WELL_KNOWN_LOGICAL_UNIT: "well known logical unit",
    PeripheralDeviceType.UNKNOWN: "unknown or no device type",
}


class InquiryDataError(ValueError):
    """INQUIRY data that can't be read; the message is the report.

    For example "INQUIRY data is 5 bytes (at least 36 bytes required)".
    """


@dataclass(frozen=True)
class InquiryData:
    """What a device says it is: its standard INQUIRY data.

    Only `parse` builds one.

    Attributes:
        raw: The bytes the device sent, trimmed to the length they give.
        peripheral_qualifier: Whether a device is there; see
            `PeripheralQualifier`.
        peripheral_device_type: What kind of device it is; see
            `PeripheralDeviceType`.
        vendor: Who made it, as its T10 vendor ID.
        product: Its model.
        revision: Its firmware's version.
    """

    raw: bytes
    peripheral_qualifier: int
    peripheral_device_type: int
    vendor: str
    product: str
    revision: str

    @classmethod
    def parse(cls, data: bytes) -> Self:
        """Return the INQUIRY data a device sent.

        Args:
            data: The data the device sent back.

        Raises:
            InquiryDataError: If it's shorter than the 36 bytes SPC-3 requires,
                or its length byte says it is.
        """
        # If the data includes byte 4, trim it to the length that byte gives.
        raw = data
        if len(raw) >= _HEADER_SIZE_BYTES:
            raw = raw[: _HEADER_SIZE_BYTES + raw[_LENGTH_BYTE]]

        # Check what's left after trimming.
        if len(raw) < _MIN_SIZE_BYTES:
            message = (
                f"INQUIRY data is {len(raw)} bytes "
                f"(at least {_MIN_SIZE_BYTES} bytes required)"
            )
            raise InquiryDataError(message)

        # Read the fields.
        return cls(
            raw=raw,
            peripheral_qualifier=raw[0] >> _QUALIFIER_SHIFT,
            peripheral_device_type=raw[0] & _DEVICE_TYPE_MASK,
            vendor=make_safe_text(raw[_VENDOR_BYTES]),
            product=make_safe_text(raw[_PRODUCT_BYTES]),
            revision=make_safe_text(raw[_REVISION_BYTES]),
        )

    def peripheral_device_type_report(self) -> str:
        """Return the device type and what it means.

        For example "SCSI device type 0x00: direct access block device, such as
        a magnetic disk", or "...: unrecognized" for a type SPC-3 doesn't list.
        """
        meaning = _PERIPHERAL_DEVICE_TYPE_MEANINGS.get(
            self.peripheral_device_type,
            "unrecognized",
        )
        return (
            f"SCSI device type 0x{self.peripheral_device_type:02X}: {meaning}"
        )

    def peripheral_qualifier_report(self) -> str:
        """Return the peripheral qualifier and what it means.

        For example "SCSI peripheral qualifier 001b: not connected". The
        qualifier is written in binary, as SPC-3 writes it.
        """
        qualifier = self.peripheral_qualifier
        if qualifier in _VENDOR_SPECIFIC_QUALIFIERS:
            meaning = "vendor specific"
        else:
            meaning = _PERIPHERAL_QUALIFIER_MEANINGS.get(
                qualifier,
                "unrecognized",
            )
        return f"SCSI peripheral qualifier {qualifier:03b}b: {meaning}"
