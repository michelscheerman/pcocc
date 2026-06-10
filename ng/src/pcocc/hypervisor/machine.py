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
"""Per-VM lifecycle: state machine, host preparation and qemu launch.

VM states are published to the key/value store (``state/vms/{rank}`` in
the per-user cluster namespace) so any pcocc command can follow VM
progress: topology -> temporary-disk -> qemu-start -> binding ->
running, plus suspend/shutdown/error.
"""
import asyncio
import os
import re
import socket
import uuid as uuid_module
from collections.abc import Awaitable
from typing import Any, Callable, Optional, Union

import yaml

from ..batch.base import BatchManager
from ..errors import CommandError, PcoccError
from ..util.proc import CommandRunner
from .qemu_args import HypervisorError, VMSpec, build_qemu_args
from .qmp import QmpError, VmQmp
from .topology import TopologyProvider

VM_STATES = ('not-started', 'topology', 'temporary-disk', 'qemu-start',
             'binding', 'running', 'suspend', 'shutdown', 'error')

QMP_CONNECT_RETRY_S = 1.0

# Spawns a detached process from an argv, returns its process handle
SpawnFunc = Callable[[list[str]], Awaitable[asyncio.subprocess.Process]]


async def default_spawn(argv: list[str]) -> asyncio.subprocess.Process:
    return await asyncio.create_subprocess_exec(
        *argv,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        start_new_session=True)


async def probe_qemu_version(runner: CommandRunner, qemu_bin: str) -> float:
    """Returns the qemu major.minor version as a float."""
    try:
        result = await runner.run([qemu_bin, '--version'])
    except CommandError as err:
        raise HypervisorError('unable to probe qemu version: '
                              + str(err)) from None

    match = re.search(r'version (\d+\.\d+)', result.stdout)
    if not match:
        raise HypervisorError('unable to parse qemu version: '
                              + result.stdout)
    return float(match.group(1))


def probe_kvm() -> bool:
    try:
        with open('/dev/kvm', 'w+'):
            return True
    except OSError:
        return False


def probe_vhost() -> bool:
    try:
        with open('/dev/vhost-net', 'r+'):
            return True
    except OSError:
        return False


class VmStateTracker:
    """Publishes and reads per-VM lifecycle state."""

    def __init__(self, batchmgr: BatchManager,
                 hostname: Optional[str] = None):
        self.batchmgr = batchmgr
        self.hostname = hostname or socket.gethostname()

    @staticmethod
    def _key(rank: int) -> str:
        return f'state/vms/{rank}'

    async def set_state(self, rank: int, state: str, desc: str,
                        value: object = None) -> None:
        assert state in VM_STATES
        await self.batchmgr.write_key(
            'cluster/user', self._key(rank),
            yaml.dump({'state': state,
                       'desc': desc,
                       'hostname': self.hostname,
                       'value': value}))

    async def get_state(self, rank: int) -> dict[str, Any]:
        data = await self.batchmgr.read_key('cluster/user', self._key(rank))
        if not data:
            return {'state': 'not-started',
                    'desc': 'waiting for batch manager',
                    'value': None}
        return yaml.safe_load(data)


class QemuMachine:
    """Prepares the host resources for one VM and drives qemu."""

    def __init__(self, batchmgr: BatchManager, runner: CommandRunner,
                 rank: int, state_dir: str,
                 topology: Optional[TopologyProvider] = None,
                 hostname: Optional[str] = None):
        self.batchmgr = batchmgr
        self.runner = runner
        self.rank = rank
        self.state_dir = state_dir
        self.topology = topology
        self.tracker = VmStateTracker(batchmgr, hostname)

        self.process: Optional[asyncio.subprocess.Process] = None
        self.qmp: Optional[VmQmp] = None

    def state_path(self, name: str) -> str:
        return os.path.join(self.state_dir, name)

    @property
    def qmp_socket_path(self) -> str:
        return self.state_path('monitor_socket')

    @property
    def console_socket_path(self) -> str:
        return self.state_path('qemu_console_socket')

    def serial_socket_path(self, port_name: str) -> str:
        return self.state_path(f'serial_{port_name}_socket')

    async def set_state(self, state: str, desc: str,
                        value: object = None) -> None:
        await self.tracker.set_state(self.rank, state, desc, value)

    # -- host-side preparation ---------------------------------------------

    async def make_image_snapshot(self, image_path: str) -> str:
        """Creates the ephemeral CoW boot disk backed by the image.

        Emulates -snapshot with qemu-img so that the disk may be saved
        later if needed.
        """
        snapshot_path = self.state_path('image_snapshot')
        try:
            await self.runner.run(['qemu-img', 'create', '-f', 'qcow2',
                                   '-b', image_path, snapshot_path])
        except CommandError:
            raise HypervisorError(
                'failed to create temporary disk') from None
        return snapshot_path

    async def make_cloud_seed(self, instance_id: Optional[str],
                              local_hostname: str,
                              user_data: Union[None, str, dict],
                              resolve_path: Callable[[str], str] = lambda p: p
                              ) -> str:
        """Generates the cloud-init no-cloud seed ISO for the VM."""
        user_data_file = self.state_path('user-data')
        meta_data_file = self.state_path('meta-data')
        iso_file = self.state_path('cloud_seed')

        try:
            with open(meta_data_file, 'w') as f:
                f.write(f'instance-id: {instance_id or uuid_module.uuid4()}\n')
                f.write(f'local-hostname: {local_hostname}\n')

            if isinstance(user_data, str):
                with open(resolve_path(user_data)) as src, \
                        open(user_data_file, 'w') as dst:
                    dst.write(src.read())
            elif isinstance(user_data, dict):
                with open(user_data_file, 'w') as f:
                    f.write('#cloud-config\n')
                    yaml.safe_dump(user_data, f)
            else:
                open(user_data_file, 'w').close()

            await self.runner.run(['genisoimage', '-output', iso_file,
                                   '-volid', 'cidata', '-joliet', '-rock',
                                   user_data_file, meta_data_file])
        except (OSError, CommandError) as err:
            raise HypervisorError('unable to generate cloud-init iso: '
                                  + str(err)) from None

        return iso_file

    # -- launch ----------------------------------------------------------------

    async def launch(self, spec: VMSpec,
                     spawn: Optional[SpawnFunc] = None,
                     connect_retry_s: float = QMP_CONNECT_RETRY_S) -> VmQmp:
        """Starts qemu (paused) and connects to its monitor.

        The VM is started with -S; the caller resumes it (or waits for
        an incoming checkpoint restore) once ready.
        """
        await self.set_state('qemu-start', 'starting qemu')

        argv = build_qemu_args(spec)
        self.process = await (spawn or default_spawn)(argv)

        # Connecting to the monitor doubles as waiting for qemu init
        qmp = VmQmp(f'pcocc-vm{self.rank}')
        while True:
            try:
                await qmp.connect(spec.qmp_socket_path)
                break
            except QmpError:
                if self.process.returncode is not None:
                    raise HypervisorError(
                        'qemu exited during init with status '
                        f'{self.process.returncode}') from None
                await asyncio.sleep(connect_retry_s)

        self.qmp = qmp

        if spec.autobind:
            await self.set_state('qemu-start', 'binding vcpus')
            await self.bind_vcpus(spec)

        return qmp

    async def bind_vcpus(self, spec: VMSpec) -> None:
        """Pins each vcpu thread to its physical core."""
        if self.topology is None:
            raise PcoccError('no topology provider for vcpu binding')
        assert self.qmp is not None

        virt_to_phys: list[int] = []
        for numa_node in sorted(spec.cores_on_numa):
            virt_to_phys.extend(spec.cores_on_numa[numa_node])

        for cpu_info in await self.qmp.query_cpus():
            cpu_id = cpu_info['CPU']
            thread_id = cpu_info['thread_id']
            phys_coreid = await self.topology.core_physical_pu(
                virt_to_phys[cpu_id])
            await self.runner.run(['taskset', '-p', '-c', phys_coreid,
                                   str(thread_id)])
