from typing import ClassVar

import pytest

from pcocc.net.tracker import (
    NetPort,
    NetworkSetupError,
    PidDaemon,
    Trackable,
    Tracker,
    find_free_port,
)
from pcocc.util.proc import FakeRunner


class FakeResource(Trackable):
    """Trackable recording create/delete calls in a class-level log."""

    log: ClassVar[list] = []

    def __init__(self, runner, name, fail_delete=False):
        super().__init__(runner)
        self.name = name
        self.fail_delete = fail_delete

    def dump_args(self):
        return {'name': self.name, 'fail_delete': self.fail_delete}

    async def create(self):
        FakeResource.log.append(('create', self.name))
        return self

    async def delete(self):
        if self.fail_delete:
            raise RuntimeError('cannot delete')
        FakeResource.log.append(('delete', self.name))


@pytest.fixture
def runner():
    return FakeRunner()


@pytest.fixture
def tracker(tmp_path, runner):
    FakeResource.log = []
    return Tracker(str(tmp_path / 'tracker.db'), runner)


async def test_create_and_cleanup_ref(tracker, runner):
    await tracker.create_with_ref('job1', FakeResource(runner, 'a'))
    await tracker.create_with_ref('job1', FakeResource(runner, 'b'))
    await tracker.create_with_ref('job2', FakeResource(runner, 'c'))

    assert FakeResource.log == [('create', 'a'), ('create', 'b'),
                                ('create', 'c')]

    await tracker.cleanup_ref('job1')

    # job1 resources deleted in reverse creation order, job2 untouched
    assert FakeResource.log[3:] == [('delete', 'b'), ('delete', 'a')]
    remaining = tracker.list_objs('FakeResource')
    assert len(remaining) == 1
    assert remaining[0][0].name == 'c'


async def test_shared_resources_survive(tracker, runner):
    shared = FakeResource(runner, 'shared')
    await tracker.create_with_ref('job1', shared)
    tracker.add_ref('job2', shared)

    await tracker.cleanup_ref('job1')
    # Still referenced by job2
    assert ('delete', 'shared') not in FakeResource.log

    await tracker.cleanup_ref('job2')
    assert ('delete', 'shared') in FakeResource.log


async def test_reclaim_leftovers(tracker, runner):
    await tracker.create_with_ref('job1', FakeResource(runner, 'a'))
    await tracker.create_with_ref('job2', FakeResource(runner, 'b'))

    # Only job2 is still active: job1's resources are leftovers
    await tracker.reclaim(['job2'])

    assert ('delete', 'a') in FakeResource.log
    assert ('delete', 'b') not in FakeResource.log


async def test_persistence_across_instances(tmp_path, runner):
    FakeResource.log = []
    db = str(tmp_path / 'tracker.db')

    tracker1 = Tracker(db, runner)
    await tracker1.create_with_ref('job1', FakeResource(runner, 'a'))
    tracker1.close()

    # A new process reloads the state and can roll it back
    tracker2 = Tracker(db, runner)
    objs = tracker2.list_objs('FakeResource')
    assert len(objs) == 1
    assert objs[0][0].name == 'a'
    assert objs[0][1] == {'job1'}

    await tracker2.cleanup_ref('job1')
    assert ('delete', 'a') in FakeResource.log


async def test_failed_delete_is_dropped(tracker, runner):
    await tracker.create_with_ref(
        'job1', FakeResource(runner, 'bad', fail_delete=True))

    # The failure is logged and the entry dropped (legacy behavior)
    await tracker.cleanup_ref('job1')
    assert tracker.list_objs('FakeResource') == []


async def test_net_port_allocation(tracker, runner):
    assert find_free_port(tracker, 60222, 60322) == 60222

    await tracker.create_with_ref('job1', NetPort(runner, 60222))
    await tracker.create_with_ref('job1', NetPort(runner, 60223))
    assert find_free_port(tracker, 60222, 60322) == 60224

    await tracker.cleanup_ref('job1')
    assert find_free_port(tracker, 60222, 60322) == 60222

    with pytest.raises(NetworkSetupError):
        find_free_port(tracker, 60222, 60222)


async def test_pid_daemon(tracker, runner, tmp_path):
    pid_file = tmp_path / 'daemon.pid'
    pid_file.write_text('999999999')  # certainly not running

    daemon = PidDaemon(runner, str(pid_file))
    await tracker.create_with_ref('job1', daemon)
    await tracker.cleanup_ref('job1')

    assert not pid_file.exists()
