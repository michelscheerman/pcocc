import asyncio

import pytest

from pcocc.errors import KeyTimeoutError
from pcocc.kvstore.memory import MemoryKeyStore


@pytest.fixture
def store():
    return MemoryKeyStore()


async def test_get_put(store):
    assert await store.get('missing') is None

    rev1 = await store.put('key', 'value1')
    kv = await store.get('key')
    assert kv is not None
    assert kv.value == 'value1'
    assert kv.mod_revision == rev1
    assert kv.create_revision == rev1

    rev2 = await store.put('key', 'value2')
    kv = await store.get('key')
    assert kv.value == 'value2'
    assert kv.mod_revision == rev2 > rev1
    assert kv.create_revision == rev1


async def test_put_new(store):
    assert await store.put_new('key', 'first') is True
    assert await store.put_new('key', 'second') is False
    kv = await store.get('key')
    assert kv.value == 'first'


async def test_put_if_revision(store):
    rev = await store.put('key', 'v1')

    assert await store.put_if_revision('key', 'v2', rev) is True
    # Now stale
    assert await store.put_if_revision('key', 'v3', rev) is False
    kv = await store.get('key')
    assert kv.value == 'v2'

    assert await store.put_if_revision('missing', 'v', 1) is False


async def test_prefix_ops(store):
    await store.put('cluster/1/a', 'x')
    await store.put('cluster/1/b', 'y')
    await store.put('cluster/2/a', 'z')

    kvs = await store.get_prefix('cluster/1/')
    assert sorted(kvs) == ['cluster/1/a', 'cluster/1/b']
    assert await store.count_prefix('cluster/') == 3

    assert await store.delete_prefix('cluster/1/') == 2
    assert await store.count_prefix('cluster/') == 1


async def test_delete(store):
    await store.put('key', 'v')
    assert await store.delete('key') is True
    assert await store.delete('key') is False
    assert await store.get('key') is None


async def test_atom_update(store):
    def increment(old):
        value = int(old) + 1 if old is not None else 0
        return str(value), value

    assert await store.atom_update('counter', increment) == 0
    assert await store.atom_update('counter', increment) == 1
    kv = await store.get('counter')
    assert kv.value == '1'


async def test_atom_update_concurrent(store):
    def increment(old):
        value = int(old) + 1 if old is not None else 1
        return str(value), value

    async def bump():
        for _ in range(20):
            await store.atom_update('counter', increment)

    await asyncio.gather(*[bump() for _ in range(5)])
    kv = await store.get('counter')
    assert kv.value == '100'


async def test_wait_existing(store):
    await store.put('key', 'v')
    kv = await store.wait('key', timeout=0.1)
    assert kv.value == 'v'


async def test_wait_timeout(store):
    with pytest.raises(KeyTimeoutError):
        await store.wait('missing', timeout=0.05)


async def test_wait_for_put(store):
    async def put_later():
        await asyncio.sleep(0.01)
        await store.put('key', 'arrived')

    task = asyncio.ensure_future(put_later())
    kv = await store.wait('key', timeout=1)
    assert kv.value == 'arrived'
    await task


async def test_wait_change(store):
    rev = await store.put('key', 'v1')

    async def change_later():
        await asyncio.sleep(0.01)
        await store.put('key', 'v2')

    task = asyncio.ensure_future(change_later())
    kv = await store.wait_change('key', rev, timeout=1)
    assert kv is not None
    assert kv.value == 'v2'
    await task

    with pytest.raises(KeyTimeoutError):
        await store.wait_change('key', kv.mod_revision, timeout=0.05)


async def test_ttl_expiry(store):
    await store.put('ephemeral', 'v', ttl=0)
    assert await store.get('ephemeral') is None

    await store.put('persistent', 'v', ttl=3600)
    assert await store.get('persistent') is not None
