# SPDX-License-Identifier: GPL-3.0-or-later
"""Sense data, read from untrusted bytes, and what each sense key means."""

# The layouts of sense data, from SPC-3 section 4.5. It comes in two standard
# formats, told apart by the response code. Response code 7Fh is vendor
# specific, with a layout the standard doesn't define.
#
# Fixed format, response codes 70h and 71h (section 4.5.3, table 26)::
#
#     byte 0       bit 7: VALID (the INFORMATION field is valid)
#                  bits 6-0: RESPONSE CODE
#     byte 1       obsolete
#     byte 2       bit 7: FILEMARK (a tape reached a file mark)
#                  bit 6: EOM (end of medium)
#                  bit 5: ILI (incorrect length indicator)
#                  bit 4: reserved
#                  bits 3-0: SENSE KEY
#     bytes 3-6    INFORMATION
#     byte 7       ADDITIONAL SENSE LENGTH (n - 7)
#     bytes 8-11   COMMAND-SPECIFIC INFORMATION
#     byte 12      ADDITIONAL SENSE CODE
#     byte 13      ADDITIONAL SENSE CODE QUALIFIER
#     byte 14      FIELD REPLACEABLE UNIT CODE
#     bytes 15-17  byte 15, bit 7: SKSV (sense key specific valid)
#                  the rest: SENSE KEY SPECIFIC
#     bytes 18-n   additional sense bytes
#
# Descriptor format, response codes 72h and 73h (section 4.5.2, table 13)::
#
#     byte 0     bit 7: reserved
#                bits 6-0: RESPONSE CODE
#     byte 1     bits 7-4: reserved
#                bits 3-0: SENSE KEY
#     byte 2     ADDITIONAL SENSE CODE
#     byte 3     ADDITIONAL SENSE CODE QUALIFIER
#     bytes 4-6  reserved
#     byte 7     ADDITIONAL SENSE LENGTH (n - 7)
#     bytes 8-n  sense data descriptors

from dataclasses import dataclass
from enum import IntEnum, unique
from typing import Self

# The fields every standard format keeps in the same place (tables 13 and 26):
# the response code in the low 7 bits of byte 0, and in byte 7 the number of
# bytes after it.
_RESPONSE_CODE_MASK = 0x7F
_LENGTH_BYTE = 7
_HEADER_SIZE_BYTES = 8
_SENSE_KEY_MASK = 0x0F


@dataclass(frozen=True)
class _Format:
    """Where one standard format keeps the sense key, ASC, and ASCQ.

    Attributes:
        sense_key_byte: Which byte holds the sense key, in its low 4 bits.
        asc_byte: Which byte holds the ASC.
        ascq_byte: Which byte holds the ASCQ.
        minimum_size_bytes: The fewest bytes that hold all three.
    """

    sense_key_byte: int
    asc_byte: int
    ascq_byte: int
    minimum_size_bytes: int


# Fixed format is in table 26, descriptor format in table 13. Each minimum size
# is the bytes up to and including the ASCQ.
_FIXED = _Format(
    sense_key_byte=2,
    asc_byte=12,
    ascq_byte=13,
    minimum_size_bytes=14,
)
_DESCRIPTOR = _Format(
    sense_key_byte=1,
    asc_byte=2,
    ascq_byte=3,
    minimum_size_bytes=4,
)


# The values are from section 4.5.1, table 12, which describes each code by its
# error type and format. A current error is the command that failed; a deferred
# one is an earlier command that failed later. 7Fh, vendor specific, isn't named
# here: any code not listed is read the same way.
@unique
class ResponseCode(IntEnum):
    """Which kind of sense data it is: current or deferred, and its format."""

    CURRENT_FIXED = 0x70
    DEFERRED_FIXED = 0x71
    CURRENT_DESCRIPTOR = 0x72
    DEFERRED_DESCRIPTOR = 0x73


# Each standard response code's format.
_FORMATS: dict[int, _Format] = {
    ResponseCode.CURRENT_FIXED: _FIXED,
    ResponseCode.DEFERRED_FIXED: _FIXED,
    ResponseCode.CURRENT_DESCRIPTOR: _DESCRIPTOR,
    ResponseCode.DEFERRED_DESCRIPTOR: _DESCRIPTOR,
}
_DEFERRED_RESPONSE_CODES = frozenset(
    {ResponseCode.DEFERRED_FIXED, ResponseCode.DEFERRED_DESCRIPTOR},
)


# The values are from T10's list of sense keys:
# https://www.t10.org/lists/2sensekey.htm. SPC-3's table 27 has the same keys,
# except that it lists Fh, COMPLETED, as reserved. Ch is obsolete and isn't
# listed.
@unique
class SenseKey(IntEnum):
    """What kind of condition sense data reports."""

    NO_SENSE = 0x0
    RECOVERED_ERROR = 0x1
    NOT_READY = 0x2
    MEDIUM_ERROR = 0x3
    HARDWARE_ERROR = 0x4
    ILLEGAL_REQUEST = 0x5
    UNIT_ATTENTION = 0x6
    DATA_PROTECT = 0x7
    BLANK_CHECK = 0x8
    VENDOR_SPECIFIC = 0x9
    COPY_ABORTED = 0xA
    ABORTED_COMMAND = 0xB
    VOLUME_OVERFLOW = 0xD
    MISCOMPARE = 0xE
    COMPLETED = 0xF


# What each sense key means, in plain words.
_SENSE_KEY_MEANINGS: dict[int, str] = {
    SenseKey.NO_SENSE: "the drive gave no reason",
    SenseKey.RECOVERED_ERROR: "the drive recovered from an error",
    SenseKey.NOT_READY: "the drive wasn't ready",
    SenseKey.MEDIUM_ERROR: "the drive couldn't read the disc",
    SenseKey.HARDWARE_ERROR: "the drive reported a hardware fault",
    SenseKey.ILLEGAL_REQUEST: "the drive rejected the request",
    SenseKey.UNIT_ATTENTION: "the drive's state changed, such as a new disc",
    SenseKey.DATA_PROTECT: "the disc is protected against this",
    SenseKey.BLANK_CHECK: "the drive found a blank area of the disc",
    SenseKey.VENDOR_SPECIFIC: "a reason specific to this drive",
    SenseKey.COPY_ABORTED: "a copy was stopped",
    SenseKey.ABORTED_COMMAND: "the drive gave up on the command",
    SenseKey.VOLUME_OVERFLOW: "the end of the disc was reached",
    SenseKey.MISCOMPARE: "the data didn't match",
    SenseKey.COMPLETED: "the command finished with a note from the drive",
}


@dataclass(frozen=True)
class SenseCode:
    """Which condition sense data reports: its sense key, ASC, and ASCQ.

    T10 lists what each sense key means, at
    https://www.t10.org/lists/2sensekey.htm, and what each ASC and ASCQ pair
    means, at https://www.t10.org/lists/asc-num.htm.

    Attributes:
        sense_key: What kind of condition it is.
        asc: Which condition it is, within its sense key.
        ascq: Detail on the ASC.
    """

    sense_key: int
    asc: int
    ascq: int


@dataclass(frozen=True)
class SenseData:
    """A drive's report of an error or other condition.

    Only `parse` builds one.

    Attributes:
        raw: The bytes the drive sent, trimmed to the length they give.
        deferred: Whether it reports a deferred error: one from an earlier
            command, found only after that command completed, as response codes
            71h and 73h mark.
        sense_code: Which condition it reports, or None if the format doesn't
            say.
    """

    raw: bytes
    deferred: bool
    sense_code: SenseCode | None

    @classmethod
    def parse(cls, sense_buffer: bytes) -> Self | None:
        """Return the sense data in a buffer that may hold more.

        Sense data in a format the standard doesn't define is kept whole, with
        no sense key.

        Args:
            sense_buffer: The buffer the drive wrote its sense data into.

        Returns:
            The sense data, or None if the drive left the buffer as zeros.
        """
        # If the drive left the buffer as zeros, there's nothing to read.
        if not any(sense_buffer):
            return None

        # Keep sense data in a format the standard doesn't define whole.
        response_code = sense_buffer[0] & _RESPONSE_CODE_MASK
        sense_format = _FORMATS.get(response_code)
        if sense_format is None:
            return cls(raw=sense_buffer, deferred=False, sense_code=None)

        # Trim to the length the sense data gives, once it's long enough to say.
        deferred = response_code in _DEFERRED_RESPONSE_CODES
        raw = sense_buffer
        if len(raw) >= _HEADER_SIZE_BYTES:
            raw = raw[: _HEADER_SIZE_BYTES + raw[_LENGTH_BYTE]]

        # Too short for a sense key: keep what there is.
        if len(raw) < sense_format.minimum_size_bytes:
            return cls(raw=raw, deferred=deferred, sense_code=None)

        # Read the sense key, ASC, and ASCQ.
        return cls(
            raw=raw,
            deferred=deferred,
            sense_code=SenseCode(
                sense_key=raw[sense_format.sense_key_byte] & _SENSE_KEY_MASK,
                asc=raw[sense_format.asc_byte],
                ascq=raw[sense_format.ascq_byte],
            ),
        )

    def sense_report(self) -> str | None:
        """Return the sense key, ASC, and ASCQ as people write them.

        For example "sense 5/53/02": the key as one hex digit, the ASC and ASCQ
        as two. A deferred error reads "deferred sense 5/53/02".

        Returns:
            The text, or None if the format doesn't give a sense key.
        """
        code = self.sense_code
        if code is None:
            return None
        text = f"{code.sense_key:X}/{code.asc:02X}/{code.ascq:02X}"
        if self.deferred:
            return f"deferred sense {text}"
        return f"sense {text}"

    def sense_key_meaning(self) -> str | None:
        """Return what the sense key means, in plain words.

        For example "the drive rejected the request" for ILLEGAL REQUEST.

        Returns:
            The meaning, or None if the format doesn't give a sense key.
        """
        if self.sense_code is None:
            return None
        return _SENSE_KEY_MEANINGS.get(
            self.sense_code.sense_key,
            "unrecognized",
        )
