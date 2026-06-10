import pytest

from pcocc.batch.local import LocalManager
from pcocc.errors import AllocationError, InvalidJobError
from pcocc.kvstore.memory import MemoryKeyStore


@pytest.fixture
def store():
    return MemoryKeyStore()


@pytest.fixture
def mgr(store):
    return LocalManager(store, 'alice', hostname='host1')


async def test_alloc_free(mgr):
    batchid = await mgr.alloc_job('myjob', 'uuid-1', 'tpl:1')
    assert batchid == 1
    assert mgr.batchid == 1

    # uuid must be unique
    with pytest.raises(AllocationError, match='uuid'):
        await mgr.alloc_job('otherjob', 'uuid-1', 'tpl:1')

    # job name must be unique per user and host
    with pytest.raises(AllocationError, match='already in use'):
        await mgr.alloc_job('myjob', 'uuid-2', 'tpl:1')

    record = await mgr.free_job('uuid-1')
    assert record.batchname == 'myjob'

    with pytest.raises(AllocationError):
        await mgr.free_job('uuid-1')

    # batchids are not reused
    assert await mgr.alloc_job('myjob', 'uuid-3', 'tpl:1') == 2


async def test_vm_topology(mgr):
    assert mgr.vm_count() == 1
    assert mgr.task_rank == 0
    assert mgr.get_host_rank(0) == 0
    assert mgr.node_rank == 0


async def test_find_job_by_name(store, mgr):
    await mgr.alloc_job('myjob', 'uuid-1', 'tpl:1')

    assert await mgr.find_job_by_name('alice', 'myjob') == 1
    assert await mgr.find_job_by_name('alice', 'myjob', host='host1') == 1

    with pytest.raises(InvalidJobError):
        await mgr.find_job_by_name('alice', 'unknown')
    with pytest.raises(InvalidJobError):
        await mgr.find_job_by_name('bob', 'myjob')

    # The same name on two other hosts is ambiguous from a third host
    other1 = LocalManager(store, 'alice', hostname='host2')
    await other1.alloc_job('shared', 'uuid-2', 'tpl:1')
    other2 = LocalManager(store, 'alice', hostname='host3')
    await other2.alloc_job('shared', 'uuid-3', 'tpl:1')

    with pytest.raises(InvalidJobError, match='ambiguous'):
        await mgr.find_job_by_name('alice', 'shared')

    # But an exact host match resolves it
    assert await mgr.find_job_by_name('alice', 'shared', host='host3') == 3


async def test_job_liveness(mgr, monkeypatch):
    import time as time_module

    # Allocate a job that started long ago (outside the grace period)
    real_time = time_module.time
    monkeypatch.setattr('pcocc.batch.local.time.time',
                        lambda: real_time() - 3600)
    await mgr.alloc_job('oldjob', 'uuid-1', 'tpl:1')
    monkeypatch.setattr('pcocc.batch.local.time.time', real_time)

    # No heartbeat: the job is considered stale for its own user
    assert await mgr.list_all_jobs() == []
    assert (await mgr.job_details_map(include_expired=True)).keys() == {1}

    # With a heartbeat it is alive again
    await mgr.update_heartbeat()
    assert await mgr.list_all_jobs() == [1]


async def test_job_details_and_definition(mgr):
    await mgr.alloc_job('myjob', 'uuid-1', 'mytpl:1')

    details = await mgr.get_job_details(user='alice')
    assert len(details) == 1
    assert details[0]['batchid'] == '1'
    assert details[0]['jobname'] == 'myjob'
    assert details[0]['state'] == 'host1'

    assert await mgr.job_definition(1) == 'mytpl:1'
    with pytest.raises(InvalidJobError):
        await mgr.job_definition(99)

    assert await mgr.get_job_details(user='bob') == []
