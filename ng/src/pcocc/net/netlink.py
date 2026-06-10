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
"""Network devices and namespaces driven through the ``ip`` tool.

All operations go through the CommandRunner seam (like the legacy
implementation, which also shelled out to ``ip``); the commands are
golden-tested. Devices are :class:`Trackable` so the tracker can roll
them back at cluster teardown.
"""
import os
import re
from typing import Callable, Optional

from ..util.proc import CommandResult, CommandRunner
from .tracker import Trackable

# Lists virtual net devices (injectable for tests)
DeviceLister = Callable[[], list[str]]


def sysfs_device_lister() -> list[str]:
    return os.listdir('/sys/devices/virtual/net')


class NetDev(Trackable):
    """A network device, optionally living in a network namespace."""

    def __init__(self, runner: CommandRunner, name: str,
                 netns: Optional[str] = None):
        super().__init__(runner)
        self.name = name
        self.netns = netns

    def dump_args(self) -> dict:
        return {'name': self.name, 'netns': self.netns}

    def _ns_prefix(self) -> list[str]:
        if self.netns:
            return ['ip', 'netns', 'exec', self.netns]
        return []

    async def run_in_ns(self, cmd: list[str],
                        check: bool = True) -> CommandResult:
        return await self.runner.run(self._ns_prefix() + cmd, check=check)

    async def set_netns(self, netns: str) -> None:
        await self.run_in_ns(['ip', 'link', 'set', self.name,
                              'netns', netns])
        self.netns = netns

    async def set_mtu(self, mtu: int) -> None:
        await self.run_in_ns(['ip', 'link', 'set', self.name,
                              'mtu', str(mtu)])

    async def set_hwaddr(self, hwaddr: str) -> None:
        await self.run_in_ns(['ip', 'link', 'set', self.name,
                              'address', hwaddr])

    async def add_ip(self, ip: str, bits: int) -> None:
        await self.run_in_ns(['ip', 'addr', 'add', f'{ip}/{bits}',
                              'dev', self.name])

    async def add_ip_idemp(self, ip: str, bits: int) -> None:
        result = await self.run_in_ns(['ip', 'addr', 'add',
                                       f'{ip}/{bits}', 'dev', self.name],
                                      check=False)
        if result.returncode != 0 and 'File exists' not in result.stderr:
            await self.run_in_ns(['ip', 'addr', 'add', f'{ip}/{bits}',
                                  'dev', self.name])

    async def add_route(self, networkbits: str,
                        gateway: Optional[str] = None) -> None:
        cmd = ['ip', 'route', 'add', networkbits]
        if gateway:
            cmd += ['via', gateway]
        await self.run_in_ns([*cmd, 'dev', self.name])

    async def enable(self) -> None:
        await self.run_in_ns(['ip', 'link', 'set', self.name, 'up'])

    async def delete(self) -> None:
        await self.run_in_ns(['ip', 'link', 'del', self.name])


class VEth(NetDev):
    def __init__(self, runner: CommandRunner, name: str,
                 peername: Optional[str] = None,
                 netns: Optional[str] = None):
        super().__init__(runner, name, netns)
        self.peername = peername or name + 'b'

    def dump_args(self) -> dict:
        return {'name': self.name, 'peername': self.peername,
                'netns': self.netns}

    async def create(self) -> 'VEth':
        await super().create()
        await self.run_in_ns(['ip', 'link', 'add', self.name,
                              'type', 'veth', 'peer', 'name',
                              self.peername])
        return self

    def peer(self) -> 'VEth':
        return VEth(self.runner, self.peername, self.name, self.netns)


class TAP(NetDev):
    async def create(self) -> 'TAP':
        await super().create()
        await self.run_in_ns(['ip', 'tuntap', 'add', self.name,
                              'mode', 'tap'])
        return self

    async def connect(self, bridge_name: str) -> None:
        await self.runner.run(['ip', 'link', 'set', self.name,
                               'master', bridge_name])


class NetNameSpace(Trackable):
    def __init__(self, runner: CommandRunner, name: str):
        super().__init__(runner)
        self.name = name

    def dump_args(self) -> dict:
        return {'name': self.name}

    async def create(self) -> 'NetNameSpace':
        await super().create()
        await self.runner.run(['ip', 'netns', 'add', self.name])
        return self

    async def delete(self) -> None:
        await self.runner.run(['ip', 'netns', 'delete', self.name])


def dev_name_from_id(prefix: str, dev_id: int) -> str:
    return f'{prefix}{dev_id}'


def id_from_dev_name(prefix: str, dev_name: str) -> int:
    if not prefix:
        raise ValueError('NetDev prefix cannot be empty')

    match = re.match(rf'^{prefix}(\d+)$', dev_name)
    if match:
        return int(match.group(1))
    return -1


def find_used_dev_ids(prefix: str,
                      lister: DeviceLister = sysfs_device_lister
                      ) -> list[int]:
    return [id_from_dev_name(prefix, dev_name)
            for dev_name in lister()
            if id_from_dev_name(prefix, dev_name) != -1]


def find_free_dev_name(prefix: str,
                       lister: DeviceLister = sysfs_device_lister) -> str:
    """First device name of the form <prefix><id> not in use."""
    used_ids = find_used_dev_ids(prefix, lister)

    free_id = len(used_ids)
    for pos, dev_id in enumerate(sorted(used_ids)):
        if pos < dev_id:
            free_id = pos
            break

    return dev_name_from_id(prefix, free_id)
