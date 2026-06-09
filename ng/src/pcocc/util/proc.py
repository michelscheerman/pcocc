#  Copyright (C) 2014-2015 CEA/DAM/DIF
#
#  This file is part of PCOCC, a tool to easily create and deploy
#  virtual machines using the resource manager of a compute cluster.
#
#  PCOCC is free software: you can redistribute it and/or modify
#  it under the terms of the GNU General Public License as published by
#  the Free Software Foundation, either version 3 of the License, or
#  (at your option) any later version.
#
#  PCOCC is distributed in the hope that it will be useful,
#  but WITHOUT ANY WARRANTY; without even the implied warranty of
#  MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE.  See the
#  GNU General Public License for more details.
#
#  You should have received a copy of the GNU General Public License
#  along with PCOCC. If not, see <http://www.gnu.org/licenses/>
"""External command execution seam.

Every external command pcocc runs (qemu-img, ovs-vsctl, scontrol, nft,
lzop, ...) goes through a :class:`CommandRunner` so that tests can inject
a :class:`FakeRunner` recording argv and replaying canned output.
"""
import asyncio
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Callable, Optional, Union

from ..errors import CommandError


@dataclass
class CommandResult:
    argv: list[str]
    returncode: int
    stdout: str = ''
    stderr: str = ''


class CommandRunner:
    """Interface for running external commands."""

    async def run(self, argv: Sequence[str], check: bool = True,
                  input_data: Optional[str] = None) -> CommandResult:
        raise NotImplementedError


class SubprocessRunner(CommandRunner):
    """Runs commands as asyncio subprocesses."""

    async def run(self, argv: Sequence[str], check: bool = True,
                  input_data: Optional[str] = None) -> CommandResult:
        argv = list(argv)
        logging.debug('Running command: %s', ' '.join(argv))
        proc = await asyncio.create_subprocess_exec(
            *argv,
            stdin=asyncio.subprocess.PIPE if input_data is not None else None,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await proc.communicate(
            input_data.encode() if input_data is not None else None)

        result = CommandResult(argv, proc.returncode or 0,
                               stdout.decode(errors='replace'),
                               stderr.decode(errors='replace'))
        if check and result.returncode != 0:
            raise CommandError(argv, result.returncode, result.stderr)

        return result


# A canned response: static result fields, or a callable computing them
FakeResponse = Union[
    tuple[int, str, str],
    Callable[[list[str]], tuple[int, str, str]],
]


class FakeRunner(CommandRunner):
    """Test double recording every call and replaying canned responses.

    Responses are registered against an argv *prefix*: the longest
    registered prefix matching the actual argv wins. Unmatched commands
    succeed with empty output by default.
    """

    def __init__(self) -> None:
        self.calls: list[list[str]] = []
        self._responses: dict[tuple[str, ...], FakeResponse] = {}

    def respond(self, argv_prefix: Sequence[str], returncode: int = 0,
                stdout: str = '', stderr: str = '') -> None:
        self._responses[tuple(argv_prefix)] = (returncode, stdout, stderr)

    def respond_with(self, argv_prefix: Sequence[str],
                     func: Callable[[list[str]], tuple[int, str, str]]) -> None:
        self._responses[tuple(argv_prefix)] = func

    def _match(self, argv: list[str]) -> Optional[FakeResponse]:
        best: Optional[tuple[str, ...]] = None
        for prefix in self._responses:
            if tuple(argv[:len(prefix)]) == prefix:
                if best is None or len(prefix) > len(best):
                    best = prefix
        return self._responses[best] if best is not None else None

    async def run(self, argv: Sequence[str], check: bool = True,
                  input_data: Optional[str] = None) -> CommandResult:
        argv = list(argv)
        self.calls.append(argv)

        response = self._match(argv)
        if response is None:
            returncode, stdout, stderr = 0, '', ''
        elif callable(response):
            returncode, stdout, stderr = response(argv)
        else:
            returncode, stdout, stderr = response

        result = CommandResult(argv, returncode, stdout, stderr)
        if check and returncode != 0:
            raise CommandError(argv, returncode, stderr)

        return result


@dataclass
class _RunnerHolder:
    runner: CommandRunner = field(default_factory=SubprocessRunner)


_default = _RunnerHolder()


def default_runner() -> CommandRunner:
    return _default.runner


def set_default_runner(runner: CommandRunner) -> None:
    _default.runner = runner
