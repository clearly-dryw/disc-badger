# SPDX-License-Identifier: GPL-3.0-or-later
"""The `Command` template is enforced."""

import argparse
import inspect
from typing import override

from disc_badger.cli.command import Command


def test_a_command_without_run_cant_be_created() -> None:
    class Incomplete(Command):
        name = "incomplete"
        help = "has no run method"

        @override
        def configure(self, parser: argparse.ArgumentParser) -> None:
            pass

    # Python refuses to create an abstract class, naming what's missing.
    assert inspect.isabstract(Incomplete)
    assert Incomplete.__abstractmethods__ == frozenset({"run"})
