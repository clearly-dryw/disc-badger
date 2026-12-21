# SPDX-License-Identifier: GPL-3.0-or-later
"""Connect to a drive through the modules for this operating system."""

import sys

from disc_badger.drive.transport import DriveDescription, Transport

# Each operating system's modules are loaded only on that system.
if sys.platform == "win32":
    from disc_badger.drive.transport import (
        transport_windows,
        transport_windows_c,
    )


def _make_unsupported_error() -> NotImplementedError:
    """Return the error for an operating system without a transport."""
    return NotImplementedError(f"Disc Badger doesn't support {sys.platform}.")


def connect(drive_name: str) -> Transport:
    """Connect to a drive by its normalized name, such as `D:`.

    Args:
        drive_name: The drive's name, as `normalize_name` returns it.

    Returns:
        A transport connected to the drive.

    Raises:
        DriveConnectError: If the drive can't be used or reached.
        NotImplementedError: If Disc Badger doesn't support this operating
            system.
    """
    if sys.platform == "win32":
        return transport_windows.TransportWindows(
            drive_name=drive_name,
            c_calls=transport_windows_c,
        )
    raise _make_unsupported_error()


def normalize_name(name: str) -> str:
    """Turn a drive name into this system's form.

    Args:
        name: The drive's name, as a user typed it.

    Returns:
        The name in this system's form, such as `D:`.

    Raises:
        ValueError: If it can't be a drive.
        NotImplementedError: If Disc Badger doesn't support this operating
            system.
    """
    if sys.platform == "win32":
        return transport_windows.normalize_name(name)
    raise _make_unsupported_error()


def describe_drive(drive_name: str) -> DriveDescription:
    """Return what the system knows about a drive, by its normalized name.

    Nothing is sent to the drive.

    Args:
        drive_name: The drive's name, as `normalize_name` returns it.

    Raises:
        DriveConnectError: If the drive can't be described.
        NotImplementedError: If Disc Badger doesn't support this operating
            system.
    """
    if sys.platform == "win32":
        return transport_windows.describe_drive(
            drive_name=drive_name,
            c_calls=transport_windows_c,
        )
    raise _make_unsupported_error()


def list_optical_drives() -> list[str]:
    """Return the optical drives this system lists, such as `D:`.

    Raises:
        DriveListError: If the system can't say which drives it has.
        NotImplementedError: If Disc Badger doesn't support this operating
            system.
    """
    if sys.platform == "win32":
        return transport_windows.list_optical_drives(transport_windows_c)
    raise _make_unsupported_error()


def check_64_bit() -> None:
    """Refuse to run on 32-bit Python, whose structures no system can use.

    Raises:
        RuntimeError: If Python is 32-bit.
    """
    # Python's documentation gives this test for a 64-bit interpreter:
    # https://docs.python.org/3/library/platform.html#platform.architecture
    if sys.maxsize <= 2**32:
        raise RuntimeError("Disc Badger needs 64-bit Python, not 32-bit")


# Check once, as this module loads, so Disc Badger refuses to run rather than
# hand any system a structure laid out for the wrong pointer size. Only the
# tests call it again.
check_64_bit()
