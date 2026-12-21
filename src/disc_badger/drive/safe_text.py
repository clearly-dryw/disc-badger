# SPDX-License-Identifier: GPL-3.0-or-later
"""ASCII text from bytes that may hold anything, made safe to show."""

# Text from a device or the system, such as a drive's INQUIRY fields, is meant
# to be printable ASCII, but its bytes may be anything, so any other byte is
# shown as a question mark. Control characters are unsafe to print: an escape
# (1Bh) starts a sequence that can recolor the terminal or rewrite what it
# shows, a carriage return (0Dh) or backspace (08h) can hide or fake text, and a
# newline (0Ah) can split a log entry or a line of JSON in two. Callers keep the
# exact bytes.
_PRINTABLE_BYTES = range(0x20, 0x7F)
_REPLACEMENT = "?"


def make_safe_text(raw: bytes) -> str:
    """Return the text in `raw`, without its null ending or trailing spaces.

    The text ends at the first null byte; any other byte that isn't printable
    ASCII becomes a question mark.

    Args:
        raw: The bytes, which may hold anything.
    """
    text_bytes, _, _ = raw.partition(b"\0")
    text = "".join(
        chr(byte) if byte in _PRINTABLE_BYTES else _REPLACEMENT
        for byte in text_bytes
    )
    return text.rstrip(" ")
