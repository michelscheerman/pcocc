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
"""Exception hierarchy shared by all pcocc modules.

The CLI catches :class:`PcoccError` centrally and turns it into a clean
message, so library code should raise rather than print-and-exit.
"""
from typing import Optional


class PcoccError(Exception):
    """Base class for all pcocc errors."""

    def __init__(self, error: str):
        super().__init__(error)
        self.error = error

    def __str__(self) -> str:
        return self.error


class InvalidConfigurationError(PcoccError):
    """Syntax or semantic error in a configuration file."""

    def __init__(self, error: str):
        super().__init__('Unable to parse configuration file: ' + error)


class CommandError(PcoccError):
    """An external command exited with a non-zero status."""

    def __init__(self, argv: 'list[str]', returncode: int, stderr: str = ''):
        self.argv = list(argv)
        self.returncode = returncode
        self.stderr = stderr
        msg = 'Command {} failed with exit status {}'.format(' '.join(argv), returncode)
        if stderr:
            msg += ': ' + stderr.strip()
        super().__init__(msg)


class KeyTimeoutError(PcoccError):
    """Timed out waiting for a key in the key/value store."""

    def __init__(self, key: str):
        super().__init__('Timeout waiting for key: ' + key)
        self.key = key


class ObjectNotFound(PcoccError):
    """An object is missing from the image repositories."""

    def __init__(self, name: str, repo: Optional[str] = None,
                 revision: Optional[int] = None):
        rev_msg = f' revision {revision}' if revision is not None else ''
        repo_msg = (f' in repository {repo}' if repo
                    else ' in configured repositories')
        super().__init__(f'Object {name}{rev_msg} not found{repo_msg}')
        self.name = name
        self.repo = repo
        self.revision = revision


class BatchError(PcoccError):
    """Generic error in the batch layer."""


class InvalidJobError(BatchError):
    """The specified job cannot be found or is ambiguous."""

    def __init__(self, error: str):
        super().__init__('Invalid job: ' + error)


class NoJobError(BatchError):
    """A command requiring a job was run outside of any job."""

    def __init__(self) -> None:
        super().__init__('this command must be run from inside a job '
                         'allocation, or a jobid/jobname must be specified')


class AllocationError(BatchError):
    """Failure to allocate batch resources."""

    def __init__(self, error: str):
        super().__init__('allocation failure: ' + error)


class AgentTransportError(PcoccError):
    """Issue while transporting a request to the in-VM agent."""

    def __init__(self, error_type: str, description: str):
        super().__init__(description)
        self.error_type = error_type
        self.description = description


class AgentCommandError(PcoccError):
    """The pcocc agent returned an error when executing a command."""

    def __init__(self, cmd: str, description: str, details: object = None):
        super().__init__(description)
        self.cmd = cmd
        self.description = description
        self.details = details
