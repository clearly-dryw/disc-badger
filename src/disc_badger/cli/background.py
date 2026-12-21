# SPDX-License-Identifier: GPL-3.0-or-later
"""Work that may wait on a drive, run so Ctrl+C still stops the command.

A call into the system, such as connecting to a drive while the system mounts a
new disc, can wait a long time, and Python can't interrupt it. Run such work
with `start`, then wait for it with `wait`: Ctrl+C then stops the command within
a moment, and Disc Badger exits without waiting for the call to return.

Only use it for work that is safe to abandon at any point: no writing, and no
cleanup that must run, since Ctrl+C leaves the work unfinished and its `finally`
blocks never run.
"""

import threading
import time
from collections.abc import Callable
from concurrent.futures import Future

# How often the waiting thread checks for Ctrl+C. Python handles Ctrl+C only
# between steps of Python code, and on Windows not while a thread waits, so the
# wait is split into slices this long.
_CTRL_C_CHECK_S = 0.1


def _run[T](
    work: Callable[[], T],
    future: Future[T],
) -> None:
    """Run `work`, and give what it returns or raises to `future`.

    Args:
        work: The work to run.
        future: Where to put what `work` returns or raises.
    """
    try:
        result = work()
    except BaseException as error:
        # Hand any exception to the waiting thread, which raises it there, as
        # concurrent.futures does; a bug then surfaces in the main thread.
        future.set_exception(error)
    else:
        future.set_result(result)


def start[T](work: Callable[[], T]) -> Future[T]:
    """Start `work` in a thread of its own.

    Args:
        work: The work to run, safe to abandon at any point.

    Returns:
        Where its result will be, for `wait`.
    """
    future: Future[T] = Future()
    # A daemon thread: Python exits without waiting for it, so a call stuck in
    # the system can't keep Disc Badger from stopping.
    thread = threading.Thread(
        target=_run,
        args=(work, future),
        daemon=True,
    )
    thread.start()
    return future


def wait[T](
    future: Future[T],
    timeout_s: float | None = None,
) -> T:
    """Return the result of work begun with `start`, raising what it raised.

    Args:
        future: Where the work's result will be, as `start` returned it.
        timeout_s: How long to wait, or None to wait as long as it takes.

    Raises:
        TimeoutError: If the work isn't done within `timeout_s`.
        KeyboardInterrupt: If the user presses Ctrl+C, which stops the wait
            within a moment.
    """
    deadline = None if timeout_s is None else time.monotonic() + timeout_s
    while True:
        # Wait one slice, but never past the deadline; once it has passed, only
        # check whether the work is done.
        slice_s = _CTRL_C_CHECK_S
        if deadline is not None:
            remaining_s = max(0.0, deadline - time.monotonic())
            slice_s = min(slice_s, remaining_s)
        try:
            return future.result(timeout=slice_s)
        except TimeoutError:
            # Raise a TimeoutError of the work's own, or this wait's once its
            # time is up; otherwise check for Ctrl+C and wait again.
            if future.done():
                raise
            if deadline is not None and time.monotonic() >= deadline:
                raise
