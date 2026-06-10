import pytest

from pcocc.hypervisor.checkpoint import (
    CheckpointError,
    GuestFreezer,
    checkpoint_img_file,
    checkpoint_mem_file,
    checkpoint_memory,
    save_drive,
    wait_for_restore,
)


class ScriptedQmp:
    """Duck-typed VmQmp returning scripted query results."""

    def __init__(self, migration_statuses=(), block_job_polls=(),
                 statuses=()):
        self.calls = []
        self._migration = list(migration_statuses)
        self._block_jobs = list(block_job_polls)
        self._statuses = list(statuses)

    async def set_migration_speed(self):
        self.calls.append('set_migration_speed')

    async def start_migration(self, dest):
        self.calls.append(('migrate', dest))

    async def query_migration(self):
        return {'status': self._migration.pop(0)}

    async def stop(self):
        self.calls.append('stop')

    async def cont(self):
        self.calls.append('cont')

    async def drive_backup(self, device, target, sync):
        self.calls.append(('drive-backup', device, target, sync))

    async def query_block_jobs(self):
        return self._block_jobs.pop(0)

    async def query_status(self):
        return self._statuses.pop(0)


class RecordingFreezer(GuestFreezer):
    def __init__(self):
        self.events = []

    async def freeze(self):
        self.events.append('freeze')

    async def thaw(self):
        self.events.append('thaw')


def test_checkpoint_paths():
    assert checkpoint_mem_file(3, '/ckpt') == '/ckpt/memory-vm3'
    assert checkpoint_img_file(3, '/ckpt') == '/ckpt/disk-vm3'


async def test_checkpoint_memory_success():
    qmp = ScriptedQmp(migration_statuses=['setup', 'active', 'completed'])
    await checkpoint_memory(qmp, '/ckpt/memory-vm0', poll_interval=0)

    assert qmp.calls == ['set_migration_speed',
                         ('migrate', '/ckpt/memory-vm0')]


async def test_checkpoint_memory_failure():
    qmp = ScriptedQmp(migration_statuses=['active', 'failed'])
    with pytest.raises(CheckpointError, match='failed'):
        await checkpoint_memory(qmp, '/ckpt/memory-vm0', poll_interval=0)


async def test_save_drive_progress():
    qmp = ScriptedQmp(block_job_polls=[
        [{'device': 'drive0', 'offset': 0, 'len': 100}],
        [{'device': 'drive0', 'offset': 50, 'len': 100}],
        [],
    ])

    progress = [p async for p in save_drive(qmp, 'drive0',
                                            '/ckpt/disk-vm0', 'top',
                                            poll_interval=0)]

    assert progress == [(0, 100), (50, 100)]
    assert ('drive-backup', 'drive0', '/ckpt/disk-vm0', 'top') in qmp.calls


async def test_save_drive_freeze_and_stop():
    qmp = ScriptedQmp(block_job_polls=[[]])
    freezer = RecordingFreezer()

    async for _ in save_drive(qmp, 'drive0', '/dst', 'full',
                              freeze=freezer, stop_vm=True,
                              poll_interval=0):
        pass

    assert freezer.events == ['freeze', 'thaw']
    assert 'stop' in qmp.calls


async def test_save_drive_thaws_on_error():
    class FailingQmp(ScriptedQmp):
        async def drive_backup(self, device, target, sync):
            raise RuntimeError('backup failed')

    freezer = RecordingFreezer()
    with pytest.raises(RuntimeError):
        async for _ in save_drive(FailingQmp(), 'drive0', '/dst', 'full',
                                  freeze=freezer, poll_interval=0):
            pass

    assert freezer.events == ['freeze', 'thaw']


async def test_save_drive_invalid_mode():
    with pytest.raises(CheckpointError, match='invalid drive save mode'):
        async for _ in save_drive(ScriptedQmp(), 'drive0', '/dst',
                                  'incremental'):
            pass


async def test_wait_for_restore():
    qmp = ScriptedQmp(statuses=['inmigrate', 'inmigrate', 'paused'])
    await wait_for_restore(qmp, poll_interval=0)
    assert qmp.calls == ['cont']

    qmp = ScriptedQmp(statuses=['paused'])
    await wait_for_restore(qmp, poll_interval=0, resume=False)
    assert qmp.calls == []
