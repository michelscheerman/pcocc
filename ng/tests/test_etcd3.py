"""Tests the etcd v3 client against an in-process fake etcd gRPC server.

The fake servicer implements the KV/Watch/Lease/Auth semantics over a
revisioned in-memory dict: the asyncio equivalent of the legacy
dict-based etcd mock, one protocol level lower.
"""
import asyncio

import grpc
import grpc.aio
import pytest

from pcocc.errors import KeyTimeoutError
from pcocc.kvstore.etcd3 import Etcd3KeyStore, prefix_range_end
from pcocc.kvstore.proto import kv_pb2, rpc_pb2, rpc_pb2_grpc


class FakeEtcdState:
    def __init__(self):
        self.revision = 0
        # key (bytes) -> (value, create_revision, mod_revision, lease)
        self.data = {}
        self.history = []  # list of (revision, Event)
        self.cond = asyncio.Condition()
        self.next_lease = 1
        self.leases = set()

    async def put(self, key, value, lease=0):
        self.revision += 1
        old = self.data.get(key)
        create_rev = old[1] if old else self.revision
        self.data[key] = (value, create_rev, self.revision, lease)

        event = kv_pb2.Event(
            type=kv_pb2.Event.PUT,
            kv=kv_pb2.KeyValue(key=key, value=value,
                               create_revision=create_rev,
                               mod_revision=self.revision, lease=lease))
        self.history.append((self.revision, event))
        async with self.cond:
            self.cond.notify_all()
        return self.revision

    async def delete(self, key):
        if key not in self.data:
            return False
        del self.data[key]
        self.revision += 1
        event = kv_pb2.Event(type=kv_pb2.Event.DELETE,
                             kv=kv_pb2.KeyValue(key=key,
                                                mod_revision=self.revision))
        self.history.append((self.revision, event))
        async with self.cond:
            self.cond.notify_all()
        return True

    def range_keys(self, key, range_end):
        if not range_end:
            return [key] if key in self.data else []
        return sorted(k for k in self.data
                      if k >= key and (range_end == b'\0' or k < range_end))

    def header(self):
        return rpc_pb2.ResponseHeader(revision=self.revision)


class FakeKV(rpc_pb2_grpc.KVServicer):
    def __init__(self, state, require_token=None):
        self.state = state
        self.require_token = require_token
        self.seen_tokens = []

    def _check_auth(self, context):
        meta = dict(context.invocation_metadata() or [])
        self.seen_tokens.append(meta.get('token'))
        if self.require_token and meta.get('token') != self.require_token:
            context.abort(grpc.StatusCode.UNAUTHENTICATED, 'invalid token')

    async def Range(self, request, context):
        self._check_auth(context)
        kvs = []
        for k in self.state.range_keys(request.key, request.range_end):
            value, create_rev, mod_rev, lease = self.state.data[k]
            kvs.append(kv_pb2.KeyValue(key=k, value=value,
                                       create_revision=create_rev,
                                       mod_revision=mod_rev, lease=lease))
        response = rpc_pb2.RangeResponse(header=self.state.header(),
                                         count=len(kvs))
        if not request.count_only:
            response.kvs.extend(kvs)
        return response

    async def Put(self, request, context):
        self._check_auth(context)
        await self.state.put(request.key, request.value, request.lease)
        return rpc_pb2.PutResponse(header=self.state.header())

    async def DeleteRange(self, request, context):
        self._check_auth(context)
        deleted = 0
        for k in self.state.range_keys(request.key, request.range_end):
            if await self.state.delete(k):
                deleted += 1
        return rpc_pb2.DeleteRangeResponse(header=self.state.header(),
                                           deleted=deleted)

    def _compare(self, cmp):
        entry = self.state.data.get(cmp.key)
        target = cmp.WhichOneof('target_union')
        if target == 'create_revision':
            actual = entry[1] if entry else 0
            return actual == cmp.create_revision
        if target == 'mod_revision':
            actual = entry[2] if entry else 0
            return actual == cmp.mod_revision
        raise NotImplementedError(target)

    async def Txn(self, request, context):
        self._check_auth(context)
        succeeded = all(self._compare(c) for c in request.compare)
        ops = request.success if succeeded else request.failure

        responses = []
        for op in ops:
            kind = op.WhichOneof('request')
            if kind == 'request_put':
                put_response = await self.Put(op.request_put, context)
                responses.append(
                    rpc_pb2.ResponseOp(response_put=put_response))
            elif kind == 'request_range':
                range_response = await self.Range(op.request_range, context)
                responses.append(
                    rpc_pb2.ResponseOp(response_range=range_response))

        return rpc_pb2.TxnResponse(header=self.state.header(),
                                   succeeded=succeeded, responses=responses)


class FakeWatch(rpc_pb2_grpc.WatchServicer):
    def __init__(self, state):
        self.state = state

    async def Watch(self, request_iterator, context):
        request = await request_iterator.__anext__()
        create = request.create_request
        key = create.key
        next_revision = create.start_revision or (self.state.revision + 1)

        yield rpc_pb2.WatchResponse(header=self.state.header(), created=True)

        while True:
            events = [e for rev, e in self.state.history
                      if rev >= next_revision and e.kv.key == key]
            if events:
                next_revision = self.state.revision + 1
                yield rpc_pb2.WatchResponse(header=self.state.header(),
                                            events=events)

            async with self.state.cond:
                await self.state.cond.wait()


class FakeLease(rpc_pb2_grpc.LeaseServicer):
    def __init__(self, state):
        self.state = state
        self.revoked = []

    async def LeaseGrant(self, request, context):
        lease_id = self.state.next_lease
        self.state.next_lease += 1
        self.state.leases.add(lease_id)
        return rpc_pb2.LeaseGrantResponse(header=self.state.header(),
                                          ID=lease_id, TTL=request.TTL)

    async def LeaseRevoke(self, request, context):
        self.state.leases.discard(request.ID)
        self.revoked.append(request.ID)
        return rpc_pb2.LeaseRevokeResponse(header=self.state.header())

    async def LeaseKeepAlive(self, request_iterator, context):
        async for request in request_iterator:
            yield rpc_pb2.LeaseKeepAliveResponse(header=self.state.header(),
                                                 ID=request.ID, TTL=60)


class FakeAuth(rpc_pb2_grpc.AuthServicer):
    def __init__(self, token='test-token'):
        self.token = token
        self.users = {}
        self.roles = {}
        self.user_roles = {}

    async def Authenticate(self, request, context):
        return rpc_pb2.AuthenticateResponse(token=self.token)

    async def UserAdd(self, request, context):
        self.users[request.name] = request.password
        return rpc_pb2.AuthUserAddResponse()

    async def RoleAdd(self, request, context):
        self.roles.setdefault(request.name, [])
        return rpc_pb2.AuthRoleAddResponse()

    async def UserGrantRole(self, request, context):
        self.user_roles.setdefault(request.user, []).append(request.role)
        return rpc_pb2.AuthUserGrantRoleResponse()

    async def RoleGrantPermission(self, request, context):
        self.roles.setdefault(request.name, []).append(
            (request.perm.permType, request.perm.key, request.perm.range_end))
        return rpc_pb2.AuthRoleGrantPermissionResponse()


class FakeEtcdServer:
    def __init__(self, require_token=None):
        self.state = FakeEtcdState()
        self.kv = FakeKV(self.state, require_token)
        self.watch = FakeWatch(self.state)
        self.lease = FakeLease(self.state)
        self.auth = FakeAuth(require_token or 'test-token')
        self.server = None
        self.port = None

    async def start(self):
        self.server = grpc.aio.server()
        rpc_pb2_grpc.add_KVServicer_to_server(self.kv, self.server)
        rpc_pb2_grpc.add_WatchServicer_to_server(self.watch, self.server)
        rpc_pb2_grpc.add_LeaseServicer_to_server(self.lease, self.server)
        rpc_pb2_grpc.add_AuthServicer_to_server(self.auth, self.server)
        self.port = self.server.add_insecure_port('127.0.0.1:0')
        await self.server.start()

    async def stop(self):
        await self.server.stop(None)


@pytest.fixture
async def etcd():
    server = FakeEtcdServer()
    await server.start()
    store = Etcd3KeyStore(f'127.0.0.1:{server.port}')
    yield server, store
    await store.close()
    await server.stop()


@pytest.mark.parametrize('prefix, expected', [
    (b'a', b'b'),
    (b'/pcocc/', b'/pcocc0'),
    (b'a\xff', b'b'),
    (b'\xff', b'\0'),
    (b'', b'\0'),
])
def test_prefix_range_end(prefix, expected):
    assert prefix_range_end(prefix) == expected


async def test_get_put_delete(etcd):
    _, store = etcd

    assert await store.get('missing') is None

    rev = await store.put('/pcocc/test', 'value')
    kv = await store.get('/pcocc/test')
    assert kv.value == 'value'
    assert kv.mod_revision == rev

    rev2 = await store.put('/pcocc/test', 'value2')
    kv = await store.get('/pcocc/test')
    assert kv.value == 'value2'
    assert kv.mod_revision == rev2 > rev
    assert kv.create_revision == rev

    assert await store.delete('/pcocc/test') is True
    assert await store.delete('/pcocc/test') is False


async def test_txn_semantics(etcd):
    _, store = etcd

    assert await store.put_new('key', 'first') is True
    assert await store.put_new('key', 'second') is False
    kv = await store.get('key')
    assert kv.value == 'first'

    assert await store.put_if_revision('key', 'updated',
                                       kv.mod_revision) is True
    assert await store.put_if_revision('key', 'stale',
                                       kv.mod_revision) is False
    kv = await store.get('key')
    assert kv.value == 'updated'


async def test_prefix_ops(etcd):
    _, store = etcd

    await store.put('/pcocc/cluster/1/a', 'x')
    await store.put('/pcocc/cluster/1/b', 'y')
    await store.put('/pcocc/cluster/2/a', 'z')

    kvs = await store.get_prefix('/pcocc/cluster/1/')
    assert sorted(kvs) == ['/pcocc/cluster/1/a', '/pcocc/cluster/1/b']
    assert await store.count_prefix('/pcocc/cluster/') == 3

    assert await store.delete_prefix('/pcocc/cluster/1/') == 2
    assert await store.count_prefix('/pcocc/cluster/') == 1


async def test_atom_update(etcd):
    _, store = etcd

    def increment(old):
        value = int(old) + 1 if old is not None else 0
        return str(value), value

    assert await store.atom_update('counter', increment) == 0
    assert await store.atom_update('counter', increment) == 1
    kv = await store.get('counter')
    assert kv.value == '1'


async def test_wait(etcd):
    _, store = etcd

    await store.put('existing', 'v')
    kv = await store.wait('existing', timeout=1)
    assert kv.value == 'v'

    with pytest.raises(KeyTimeoutError):
        await store.wait('missing', timeout=0.1)

    async def put_later():
        await asyncio.sleep(0.05)
        await store.put('later', 'arrived')

    task = asyncio.ensure_future(put_later())
    kv = await store.wait('later', timeout=5)
    assert kv.value == 'arrived'
    await task


async def test_wait_change(etcd):
    _, store = etcd

    rev = await store.put('key', 'v1')

    async def change_later():
        await asyncio.sleep(0.05)
        await store.put('key', 'v2')

    task = asyncio.ensure_future(change_later())
    kv = await store.wait_change('key', rev, timeout=5)
    assert kv is not None
    assert kv.value == 'v2'
    await task

    with pytest.raises(KeyTimeoutError):
        await store.wait_change('key', kv.mod_revision, timeout=0.1)


async def test_lease_put_ttl(etcd):
    server, store = etcd

    await store.put('heartbeat', '', ttl=60)
    _, _, _, lease = server.state.data[b'heartbeat']
    assert lease in server.state.leases


async def test_auth_token():
    server = FakeEtcdServer(require_token='secret-token')
    await server.start()
    store = Etcd3KeyStore(f'127.0.0.1:{server.port}',
                          username='alice', password='pw')
    try:
        await store.put('key', 'v')
        kv = await store.get('key')
        assert kv.value == 'v'
        # All KV calls carried the authentication token
        assert set(server.kv.seen_tokens) == {'secret-token'}
    finally:
        await store.close()
        await server.stop()


async def test_auth_admin_provisioning():
    from pcocc.kvstore import auth

    server = FakeEtcdServer()
    await server.start()
    admin = Etcd3KeyStore(f'127.0.0.1:{server.port}')
    try:
        await auth.provision_user(admin, 'bob', 'pw')

        assert server.auth.users == {'bob': 'pw'}
        assert server.auth.user_roles == {'bob': ['pcocc-user-bob']}

        grants = server.auth.roles['pcocc-user-bob']
        granted_prefixes = {g[1] for g in grants}
        assert b'/pcocc/global/users/bob/' in granted_prefixes
        assert b'/pcocc/cluster/users/bob/' in granted_prefixes
        assert b'/pcocc/cluster/' in granted_prefixes
        assert b'/pcocc/global/public/' in granted_prefixes
    finally:
        await admin.close()
        await server.stop()


def test_password_files(tmp_path):
    from pcocc.kvstore import auth

    assert auth.load_password(str(tmp_path)) is None

    password = auth.get_or_create_password(str(tmp_path))
    assert len(password) == 32

    # Stable on reload, stored read-only
    assert auth.get_or_create_password(str(tmp_path)) == password
    import os
    mode = os.stat(auth.password_file_path(str(tmp_path))).st_mode & 0o777
    assert mode == 0o400
