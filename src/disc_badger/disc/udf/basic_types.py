# SPDX-License-Identifier: GPL-3.0-or-later
"""Basic types, as ECMA-167 part 1 section 7 calls them: numbers and text.

It also spells out names as the standards write them, for messages.
"""

from disc_badger.disc.disc_format_error import DiscFormatError

# A dstring, from ECMA-167 part 1 section 7.2.12, counting from 0 as UDF 2.60
# section 2.1.3 restates it; n is the field's size::
#
#     bytes 0 to n-2  the characters, in OSTA Compressed Unicode, then zeros
#     byte n-1        how many bytes the characters use
#
# OSTA Compressed Unicode, from UDF 2.60 section 2.1.1::
#
#     byte 0    Compression ID (8: one byte per character; 16: two bytes per
#               character, most significant first)
#     bytes 1-  Compressed Bit Stream
_COMPRESSION_ID_8_BITS = 8
_COMPRESSION_ID_16_BITS = 16
_UTF16_UNIT_SIZE_BYTES = 2

# An EntityID (a regid in ECMA-167), from UDF 2.60 section 2.1.5::
#
#     byte 0       Flags
#     bytes 1-23   Identifier (ASCII, ended by zeros)
#     bytes 24-31  Identifier Suffix
_ENTITY_ID_IDENTIFIER_BYTES = slice(1, 24)


def parse_uint(raw: bytes) -> int:
    """Return the little-endian unsigned integer in `raw`.

    Args:
        raw: The integer's bytes, least significant first.
    """
    return int.from_bytes(raw, byteorder="little")


def decode_compressed_unicode(raw: bytes) -> str:
    """Return the text in OSTA Compressed Unicode bytes; "" if `raw` is empty.

    A UTF-16 half pair becomes U+FFFD.

    Args:
        raw: The bytes, starting with their Compression ID.

    Raises:
        DiscFormatError: If the Compression ID is neither 8 nor 16.
    """
    # Read the Compression ID, if any, and check it's one this reader knows.
    if not raw:
        return ""
    compression_id = raw[0]
    if compression_id not in (_COMPRESSION_ID_8_BITS, _COMPRESSION_ID_16_BITS):
        message = (
            f"Compression ID {compression_id} is neither "
            f"{_COMPRESSION_ID_8_BITS} nor {_COMPRESSION_ID_16_BITS}"
        )
        raise DiscFormatError(message)

    # Decode the characters after the Compression ID. Byte 1 of 16-bit text
    # pairs with byte 2, and so on; an odd byte at the end has no pair.
    characters = raw[1:]
    if compression_id == _COMPRESSION_ID_8_BITS:
        return characters.decode("latin-1")
    paired_size_bytes = len(characters) - (
        len(characters) % _UTF16_UNIT_SIZE_BYTES
    )
    paired = characters[:paired_size_bytes]
    return paired.decode("utf-16-be", errors="replace")


def decode_dstring(raw: bytes) -> str:
    """Return the text in a dstring field; "" if it holds none.

    Characters in an unknown compression give "" too. A UTF-16 half pair becomes
    U+FFFD.

    Args:
        raw: The whole field, its length byte last.
    """
    # Decode the bytes in use, which can't be more than the field holds. Text in
    # an unknown compression can't be read, so it counts as none.
    used_size_bytes = min(raw[-1], len(raw) - 1)
    try:
        return decode_compressed_unicode(raw[:used_size_bytes])
    except DiscFormatError:
        return ""


def parse_entity_identifier(entity_id: bytes) -> str:
    """Return the Identifier of an EntityID, without its zeros.

    Args:
        entity_id: The EntityID's 32 bytes.
    """
    identifier = entity_id[_ENTITY_ID_IDENTIFIER_BYTES].rstrip(b"\0")
    return identifier.decode("latin-1")


def format_standard_name(name: str) -> str:
    """Return an enum member's name as the standards write it.

    `PRIMARY_VOLUME_DESCRIPTOR` becomes "Primary Volume Descriptor".

    Args:
        name: The member's name.
    """
    return name.replace("_", " ").title()
