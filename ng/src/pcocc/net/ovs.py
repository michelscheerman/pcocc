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
"""Open vSwitch bridges, OpenFlow programming and tunnels.

Driven through ovs-vsctl/ovs-ofctl subprocesses (no maintained Python
bindings exist); flow rules can be accumulated and pushed in one batch
through a flow file like the legacy implementation.
"""
import re
import tempfile
from typing import Optional

from ..errors import PcoccError
from ..util.proc import CommandRunner
from .netlink import NetDev
from .tracker import Trackable

OPENFLOW_VERSION = '-OOpenFlow13'


def format_flow(match: Optional[str], action: Optional[str],
                table: Optional[int] = 0, priority: Optional[int] = 1000,
                cookie: Optional[str] = None) -> str:
    """Formats an OpenFlow rule the way ovs-ofctl expects it."""
    flow = '{table}{priority}{cookie}{match}{action}'.format(
        table=f'table={table},' if table else '',
        priority=f'priority={priority},' if priority is not None else '',
        cookie=f'cookie={cookie},' if cookie is not None else '',
        match=f'{match},' if match else '',
        action=f'actions={action}' if action else '')

    if flow.endswith(','):
        flow = flow[:-1]

    return flow


class OVSBridge(NetDev):
    def __init__(self, runner: CommandRunner, name: str,
                 netns: Optional[str] = None):
        super().__init__(runner, name, netns)
        self._defer = False
        self._deferred_flows: list[str] = []

    async def create(self) -> 'OVSBridge':
        await Trackable.create(self)
        await self.run_in_ns(['ovs-vsctl', '--may-exist', 'add-br',
                              self.name])
        # Drop the default normal-forwarding flow: pcocc programs all
        # forwarding explicitly
        await self.run_in_ns(['ovs-ofctl', 'del-flows', OPENFLOW_VERSION,
                              self.name, '--strict', 'priority=0'])
        return self

    async def delete(self) -> None:
        await self.run_in_ns(['ovs-vsctl', '--if-exist', 'del-br',
                              self.name])

    async def set_hwaddr(self, hwaddr: str) -> None:
        await self.run_in_ns(['ovs-vsctl', 'set', 'bridge', self.name,
                              f'other-config:hwaddr={hwaddr}'])

    def defer(self, enable: bool = True) -> None:
        self._defer = enable

    async def add_flow(self, match: Optional[str], action: str,
                       table: int = 0, priority: Optional[int] = 1000,
                       cookie: Optional[str] = None) -> None:
        flow = format_flow(match, action, table, priority, cookie)

        if self._defer:
            self._deferred_flows.append(flow)
        else:
            await self.run_in_ns(['ovs-ofctl', 'add-flow',
                                  OPENFLOW_VERSION, self.name, flow])

    async def push_flows(self) -> None:
        with tempfile.NamedTemporaryFile('w', suffix='.flows',
                                         delete=False) as f:
            f.write('\n'.join(self._deferred_flows))
            flowfile = f.name

        await self.run_in_ns(['ovs-ofctl', 'add-flows', OPENFLOW_VERSION,
                              self.name, flowfile])
        self._deferred_flows = []

    async def del_flows(self, match: Optional[str] = None,
                        action: Optional[str] = None,
                        table: Optional[int] = None,
                        priority: Optional[int] = None,
                        cookie: Optional[str] = None) -> None:
        flow = format_flow(match, action, table, priority, cookie)
        await self.run_in_ns(['ovs-ofctl', 'del-flows', OPENFLOW_VERSION,
                              self.name, flow])

    async def create_group(self, group_id: int) -> None:
        await self.run_in_ns(['ovs-ofctl', 'add-group', OPENFLOW_VERSION,
                              self.name,
                              f'group_id={group_id},type=all'])

    async def set_group_members(self, group_id: int,
                                members: list[int]) -> None:
        buckets = ''.join(f',bucket=output:{m}' for m in members)
        await self.run_in_ns(['ovs-ofctl', 'mod-group', OPENFLOW_VERSION,
                              self.name,
                              f'group_id={group_id},type=all' + buckets])

    async def add_port(self, dev_name: str) -> int:
        await self.run_in_ns(['ovs-vsctl', '--may-exist', 'add-port',
                              self.name, dev_name])
        return await self.get_port_id(dev_name)

    async def del_port(self, dev_name: str) -> None:
        await self.run_in_ns(['ovs-vsctl', 'del-port', self.name,
                              dev_name])

    async def get_port_id(self, dev_name: str) -> int:
        result = await self.run_in_ns(['ovs-ofctl', 'show', self.name])
        match = re.search(rf'(\d+)\({dev_name}\)', result.stdout)
        if not match:
            raise PcoccError(f'{dev_name} not found on {self.name}')
        return int(match.group(1))

    async def add_tunnel(self, tun_name: str, tun_type: str,
                         remote_ip: str, tun_id: int) -> int:
        """Adds an encapsulation tunnel port towards a remote host."""
        await self.runner.run(['ovs-vsctl', 'add-port', self.name,
                               tun_name, '--', 'set', 'interface',
                               tun_name, f'type={tun_type}',
                               f'options:remote_ip={remote_ip}',
                               f'options:key={tun_id}'])
        return await self.get_port_id(tun_name)


class OVSCookie(Trackable):
    """Tracks flows tagged with a cookie for collective removal."""

    def __init__(self, runner: CommandRunner, value: str, bridge: str,
                 netns: Optional[str] = None):
        super().__init__(runner)
        self.value = value
        self.bridge = bridge
        self.netns = netns

    def dump_args(self) -> dict:
        return {'value': self.value, 'bridge': self.bridge,
                'netns': self.netns}

    async def create(self) -> 'OVSCookie':
        await super().create()
        return self

    async def delete(self) -> None:
        bridge = OVSBridge(self.runner, self.bridge, self.netns)
        await bridge.del_flows(cookie=f'{self.value}/-1')
