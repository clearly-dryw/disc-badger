# SPDX-License-Identifier: GPL-3.0-or-later
"""UDF's basic types: dstrings."""

import pytest

from disc_badger.disc.udf.basic_types import decode_dstring
from tests.fakes import (
    COMPRESSION_ID_16_BITS,
    dstring,
)


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (dstring("MY_DISC", size_bytes=32), "MY_DISC"),
        (
            dstring(
                "Ünïcode 映画",
                size_bytes=32,
                compression_id=COMPRESSION_ID_16_BITS,
            ),
            "Ünïcode 映画",
        ),
        (bytes(32), ""),
        # An odd byte at the end of 16-bit text has no pair, so is left out.
        (b"\x10\x00A\x00" + bytes(27) + b"\x04", "A"),
        # A half of a UTF-16 pair can't be decoded.
        (b"\x10\xd8\x00\x00A" + bytes(26) + b"\x05", "\ufffdA"),
        # A Compression ID UDF doesn't define.
        (b"\x07AB" + bytes(28) + b"\x03", ""),
        # More bytes in use than the field holds: only the field is read.
        (b"\x08" + b"A" * 30 + b"\xff", "A" * 30),
    ],
    ids=[
        "8-bit",
        "16-bit",
        "empty",
        "odd byte",
        "half pair",
        "unknown compression",
        "length too large",
    ],
)
def test_decode_dstring(
    raw: bytes,
    text: str,
) -> None:
    assert decode_dstring(raw) == text
