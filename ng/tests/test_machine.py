import asyncio

import pytest
import yaml

from fake_qmp import FakeQmpServer
from pcocc.batch.base import BatchManager
from pcocc.hypervisor.machine import QemuMachine, VmStateTracker, probe_qemu_version
from pcocc.hypervisor.qemu_args import HypervisorError, VMSpec
from pcocc.hypervisor.topology import FakeTopology
from pcocc.kvstore.memory import MemoryKeyStore


class FakeBatch(BatchManager):
    def __init__(self):
        super().__init__(MemoryKeyStore(), 'alice')
        self.batchid = 100


class FakeProcess:
    def __init__(self, returncode=None):
        self.returncode = returncode


@pytest.fixture
def batch():
    return FakeBatch()


async def test_state_tracker(batch):
    tracker = VmStateTracker(batch, hostname='node1')

    state = await tracker.get_state(0)
    assert state['state'] == 'not-started'

    await tracker.set_state(0, 'running', 'vm is running', value=42)
    state = await tracker.get_state(0)
    assert state == {'state': 'running', 'desc': 'vm is running',
                     'hostname': 'node1', 'value': 42}

    raw = await batch.kvstore.get(
        '/pcocc/cluster/users/alice/100/state/vms/0')
    assert yaml.safe_load(raw.value)['state'] == 'running'


async def test_probe_qemu_version(fake_runner):
    fake_runner.respond(
        ['qemu-system-x86_64', '--version'],
        stdout='QEMU emulator version 6.2.0 (qemu-6.2.0-1.el9)\n')

    assert await probe_qemu_version(fake_runner,
                                    'qemu-system-x86_64') == 6.2


async def test_make_image_snapshot(batch, fake_runner, tmp_path):
    machine = QemuMachine(batch, fake_runner, 0, str(tmp_path))

    snapshot = await machine.make_image_snapshot('/repo/data/ab/abcd')

    assert snapshot == str(tmp_path / 'image_snapshot')
    assert fake_runner.calls == [['qemu-img', 'create', '-f', 'qcow2',
                                  '-b', '/repo/data/ab/abcd', snapshot]]


async def test_make_cloud_seed_dict_user_data(batch, fake_runner, tmp_path):
    machine = QemuMachine(batch, fake_runner, 0, str(tmp_path))

    iso = await machine.make_cloud_seed('my-instance', 'vm0',
                                        {'packages': ['vim']})

    assert iso == str(tmp_path / 'cloud_seed')
    meta = (tmp_path / 'meta-data').read_text()
    assert 'instance-id: my-instance' in meta
    assert 'local-hostname: vm0' in meta

    user_data = (tmp_path / 'user-data').read_text()
    assert user_data.startswith('#cloud-config')
    assert yaml.safe_load(user_data) == {'packages': ['vim']}

    assert fake_runner.calls[0][:2] == ['genisoimage', '-output']


async def test_make_cloud_seed_file_user_data(batch, fake_runner, tmp_path):
    source = tmp_path / 'my-user-data'
    source.write_text('#!/bin/sh\necho hello\n')

    machine = QemuMachine(batch, fake_runner, 0, str(tmp_path))
    await machine.make_cloud_seed(None, 'vm0', str(source))

    assert (tmp_path / 'user-data').read_text() == source.read_text()
    # A random instance-id was generated
    assert 'instance-id: ' in (tmp_path / 'meta-data').read_text()


async def test_launch_connects_and_binds(batch, fake_runner, tmp_path):
    topology = FakeTopology({0: 0, 1: 0, 2: 1, 3: 1})
    machine = QemuMachine(batch, fake_runner, 0, str(tmp_path),
                          topology=topology, hostname='node1')

    spec = VMSpec(num_cores=4, cores_on_numa={0: [0, 1], 1: [2, 3]},
                  autobind=True,
                  qmp_socket_path=machine.qmp_socket_path,
                  console_socket_path=machine.console_socket_path)

    # The fake qemu: a QMP server listening where qemu would
    server = FakeQmpServer()
    server.handlers['query-cpus'] = [
        {'CPU': 0, 'thread_id': 1000},
        {'CPU': 1, 'thread_id': 1001},
        {'CPU': 2, 'thread_id': 1002},
        {'CPU': 3, 'thread_id': 1003}]
    await server.start(spec.qmp_socket_path)

    spawned = []

    async def fake_spawn(argv):
        spawned.append(argv)
        return FakeProcess()

    qmp = await machine.launch(spec, spawn=fake_spawn)

    assert spawned[0][0] == 'qemu-system-x86_64'

    # vcpus were pinned to their physical cores via taskset
    assert ['taskset', '-p', '-c', '0', '1000'] in fake_runner.calls
    assert ['taskset', '-p', '-c', '3', '1003'] in fake_runner.calls

    state = await machine.tracker.get_state(0)
    assert state['state'] == 'qemu-start'
    assert state['desc'] == 'binding vcpus'

    await qmp.disconnect()
    await server.stop()


async def test_launch_fails_when_qemu_exits(batch, fake_runner, tmp_path):
    machine = QemuMachine(batch, fake_runner, 0, str(tmp_path))
    spec = VMSpec(qmp_socket_path=str(tmp_path / 'never_created'),
                  console_socket_path=str(tmp_path / 'console'))

    async def fake_spawn(argv):
        return FakeProcess(returncode=1)

    with pytest.raises(HypervisorError, match='exited during init'):
        await machine.launch(spec, spawn=fake_spawn,
                             connect_retry_s=0.01)
    await asyncio.sleep(0)
