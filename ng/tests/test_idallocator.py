import pytest

from pcocc.batch.base import BatchManager
from pcocc.errors import KeyTimeoutError, PcoccError
from pcocc.kvstore.memory import MemoryKeyStore
from pcocc.net.idallocator import IDAllocator


class FakeBatch(BatchManager):
    """Minimal batch manager with a controllable active job list."""

    def __init__(self, kvstore):
        super().__init__(kvstore, 'alice')
        self.joblist = []
        self.node_rank = 0
        self.batchid = 100

    async def list_all_jobs(self):
        return self.joblist


@pytest.fixture
def batch():
    return FakeBatch(MemoryKeyStore())


async def test_range_alloc(batch):
    batch.joblist = [100, 101]

    ida = IDAllocator(batch, 'test/single', 100)
    ids_100 = []
    ids_101 = []

    # Allocate 50 ids per job
    batch.batchid = 100
    for _ in range(5):
        ids_100 += await ida.alloc(10)

    batch.batchid = 101
    for _ in range(5):
        ids_101 += await ida.alloc(10)

    assert len(ids_100) == 50
    assert len(ids_101) == 50
    assert len(set(ids_100 + ids_101)) == 100

    # No more available ids
    with pytest.raises(PcoccError):
        ids_101 += await ida.alloc(1)

    # Free 40 ids from job 100
    batch.batchid = 100
    await ida.free(ids_100[5:45])

    # Free ids from wrong job: no effect
    batch.batchid = 101
    await ida.free(ids_100)

    # Unable to allocate 50 ids
    with pytest.raises(PcoccError):
        ids_101 += await ida.alloc(50)

    # 40 ids available
    ids_101 += await ida.alloc(40)
    assert len(ids_101) == 90
    assert len(set(ids_100[0:5] + ids_100[45:50] + ids_101)) == 100

    # Make job 100 inactive: its leftover ids get garbage collected
    batch.joblist = [101]

    ids_101 += await ida.alloc(10)
    assert len(ids_101) == 100
    assert len(set(ids_101)) == 100

    await ida.free(ids_101)


async def test_single_alloc(batch):
    batch.joblist = [100]
    batch.batchid = 100

    ida = IDAllocator(batch, 'test/single', 2)

    id1 = await ida.alloc_one()
    id2 = await ida.alloc_one()

    assert id1 != id2

    # Unable to allocate a third id
    with pytest.raises(PcoccError):
        await ida.alloc_one()

    await ida.free_one(id1)
    id1 = await ida.alloc_one()
    assert id1 != id2

    await ida.free([id1, id2])


async def test_coll_alloc(batch):
    batch.joblist = [100]
    batch.batchid = 100
    batch.node_rank = 0

    ida = IDAllocator(batch, 'test/single', 1)

    id1_a = await ida.coll_alloc_one(0, 'test1')

    # Wrong key: the non-master node times out waiting for the broadcast
    batch.node_rank = 1
    with pytest.raises(KeyTimeoutError):
        await ida.coll_alloc_one(0, 'badkey', timeout=0.05)

    id1_b = await ida.coll_alloc_one(0, 'test1')
    assert id1_a == id1_b

    # Unable to allocate a second id
    batch.node_rank = 0
    with pytest.raises(PcoccError):
        await ida.coll_alloc_one(0, 'test2')
    batch.node_rank = 1
    with pytest.raises(KeyTimeoutError):
        await ida.coll_alloc_one(0, 'test2', timeout=0.05)

    await ida.free_one(id1_a)


def test_invalid_count(batch):
    with pytest.raises(ValueError):
        IDAllocator(batch, 'test/single', 0)
