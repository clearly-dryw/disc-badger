# SPDX-License-Identifier: GPL-3.0-or-later
"""Work run in the background, so Ctrl+C still stops the command."""

import threading

import pytest

from disc_badger.cli import background

# Long enough for a test that's stuck to fail rather than hang; a test that
# passes never waits this long.
STUCK_S = 5


def test_wait_returns_what_the_work_returns() -> None:
    assert background.wait(background.start(lambda: "done")) == "done"


def test_wait_raises_what_the_work_raises() -> None:
    def fail() -> None:
        raise ValueError("a bug")

    with pytest.raises(ValueError, match="a bug"):
        background.wait(background.start(fail))


def test_a_timeout_the_work_raises_isnt_waited_out() -> None:
    def time_out() -> None:
        raise TimeoutError("the work's own")

    with pytest.raises(TimeoutError, match="the work's own"):
        background.wait(background.start(time_out))


def test_wait_gives_up_after_its_timeout_and_can_wait_again() -> None:
    release = threading.Event()

    def blocked() -> str:
        _ = release.wait(STUCK_S)  # whether it was set doesn't matter here
        return "done"

    future = background.start(blocked)
    with pytest.raises(TimeoutError):
        # It raises, so there is no result to use.
        _ = background.wait(future, timeout_s=0)
    release.set()
    assert background.wait(future) == "done"


def test_the_work_runs_in_a_thread_python_doesnt_wait_for_at_exit() -> None:
    release = threading.Event()
    daemon: list[bool] = []

    def record() -> None:
        daemon.append(threading.current_thread().daemon)
        _ = release.wait(STUCK_S)  # whether it was set doesn't matter here

    future = background.start(record)
    release.set()
    background.wait(future)
    assert daemon == [True]
