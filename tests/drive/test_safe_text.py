# SPDX-License-Identifier: GPL-3.0-or-later
"""ASCII text from bytes that may hold anything, made safe to show."""

import pytest

from disc_badger.drive.safe_text import safe_text


@pytest.mark.parametrize(
    ("raw", "text"),
    [
        (b"FAKE-1.0", "FAKE-1.0"),  # punctuation kept
        (b"FAKE    ", "FAKE"),  # trailing spaces dropped
        (b"  FAKE", "  FAKE"),  # leading spaces kept, as the device sent them
        (b"FAKE\0\0\0\0", "FAKE"),  # ends at the first null
        (b"FAKE\0junk", "FAKE"),  # nothing after a null is read
        (b"FA\x1bKE", "FA?KE"),  # an escape, which could rewrite the terminal
        (b"FAKE\r\n", "FAKE??"),  # line breaks, which could fake output
        (b"FA\xffKE", "FA?KE"),  # not ASCII at all
        (b"", ""),
    ],
)
def test_safe_text(
    raw: bytes,
    text: str,
) -> None:
    assert safe_text(raw) == text
