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
"""Qemu monitor access over QMP (via the qemu.qmp asyncio library)."""
import logging
from typing import Any, Optional

from qemu.qmp import QMPClient
from qemu.qmp.error import QMPError
from qemu.qmp.protocol import ConnectError

from ..errors import PcoccError


class QmpError(PcoccError):
    def __init__(self, error: str):
        super().__init__('Qemu monitor error: ' + error)


class VmQmp:
    """QMP connection to one VM, exposing the commands pcocc uses."""

    def __init__(self, name: str = 'pcocc-vm'):
        self._client = QMPClient(name)

    async def connect(self, socket_path: str) -> None:
        try:
            await self._client.connect(socket_path)
        except (ConnectError, OSError) as err:
            raise QmpError('could not connect to monitor socket: '
                           + str(err)) from None

    async def disconnect(self) -> None:
        try:
            await self._client.disconnect()
        except QMPError as err:
            logging.debug('error disconnecting from QMP: %s', err)

    async def execute(self, cmd: str,
                      arguments: Optional[dict] = None) -> Any:
        try:
            return await self._client.execute(cmd, arguments)
        except QMPError as err:
            raise QmpError(f'{cmd} failed: {err}') from None

    # -- VM lifecycle -----------------------------------------------------

    async def stop(self) -> None:
        await self.execute('stop')

    async def cont(self) -> None:
        await self.execute('cont')

    async def quit(self) -> None:
        await self.execute('quit')

    async def system_reset(self) -> None:
        await self.execute('system_reset')

    async def system_powerdown(self) -> None:
        await self.execute('system_powerdown')

    # -- queries ----------------------------------------------------------

    async def query_status(self) -> str:
        result = await self.execute('query-status')
        return result['status']

    async def query_migration(self) -> dict:
        return await self.execute('query-migrate')

    async def query_block_jobs(self) -> list:
        return await self.execute('query-block-jobs')

    async def query_dump(self) -> dict:
        return await self.execute('query-dump')

    async def query_cpus(self) -> list:
        return await self.execute('query-cpus')

    # -- operations -------------------------------------------------------

    async def dump_guest_memory(self, dump_file: str) -> None:
        await self.execute('dump-guest-memory',
                           {'paging': True,
                            'detach': True,
                            'protocol': f'file:{dump_file}'})

    async def set_migration_speed(self, value: int = 4294967296) -> None:
        await self.execute('migrate_set_speed', {'value': value})

    async def start_migration(self, dest_mem_file: str) -> None:
        """Starts dumping the VM memory, compressed, to a file."""
        await self.execute('migrate',
                           {'uri': f'exec:lzop > {dest_mem_file}'})

    async def cancel_migration(self) -> None:
        await self.execute('migrate_cancel')

    async def drive_backup(self, device: str, target: str,
                           sync: str) -> None:
        await self.execute('drive-backup', {'device': device,
                                            'target': target,
                                            'sync': sync})

    async def block_job_cancel(self, device: str) -> None:
        await self.execute('block-job-cancel', {'device': device})

    async def human_monitor_command(self, command_line: str) -> Any:
        return await self.execute('human-monitor-command',
                                  {'command-line': command_line})
