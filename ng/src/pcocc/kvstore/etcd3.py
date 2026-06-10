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
"""KeyStore backed by the etcd v3 gRPC API.

A small in-house asyncio client covering the KV/Watch/Lease/Auth surface
pcocc needs, mapping the legacy etcd v2 semantics onto v3: TTL keys
become leases with a background keepalive, compare-and-swap becomes
transactions on mod/create revisions and blocking reads become watches
from a start revision.
"""
import asyncio
import logging
from collections.abc import Awaitable
from typing import Any, Callable, Optional, TypeVar

import grpc
import grpc.aio

from ..errors import KeyTimeoutError, PcoccError
from .base import KeyStore, KeyValue
from .proto import auth_pb2, kv_pb2, rpc_pb2, rpc_pb2_grpc

T = TypeVar('T')

# Permission grant types for grant_role_permission
PERM_READ = auth_pb2.Permission.READ
PERM_WRITE = auth_pb2.Permission.WRITE
PERM_READWRITE = auth_pb2.Permission.READWRITE


def prefix_range_end(prefix: bytes) -> bytes:
    """Returns the exclusive upper bound covering all keys with prefix."""
    if not prefix:
        # Range over the whole keyspace
        return b'\0'
    end = bytearray(prefix)
    for i in reversed(range(len(end))):
        if end[i] < 0xff:
            end[i] += 1
            return bytes(end[:i + 1])
    # All 0xff: range to the end of the keyspace
    return b'\0'


def _to_keyvalue(kv: kv_pb2.KeyValue) -> KeyValue:
    return KeyValue(kv.key.decode(), kv.value.decode(),
                    kv.create_revision, kv.mod_revision)


class Etcd3KeyStore(KeyStore):
    def __init__(self, endpoint: str,
                 username: Optional[str] = None,
                 password: Optional[str] = None,
                 ca_cert: Optional[str] = None):
        self._endpoint = endpoint
        self._username = username
        self._password = password
        self._ca_cert = ca_cert

        if ca_cert:
            with open(ca_cert, 'rb') as f:
                credentials = grpc.ssl_channel_credentials(f.read())
            self._channel = grpc.aio.secure_channel(endpoint, credentials)
        else:
            self._channel = grpc.aio.insecure_channel(endpoint)

        self._kv = rpc_pb2_grpc.KVStub(self._channel)
        self._watch = rpc_pb2_grpc.WatchStub(self._channel)
        self._lease = rpc_pb2_grpc.LeaseStub(self._channel)
        self._auth = rpc_pb2_grpc.AuthStub(self._channel)

        self._token: Optional[str] = None
        self._keepalive_tasks: dict[int, asyncio.Task[None]] = {}

    # -- authentication ------------------------------------------------

    async def _authenticate(self) -> None:
        assert self._username is not None and self._password is not None
        response = await self._auth.Authenticate(
            rpc_pb2.AuthenticateRequest(name=self._username,
                                        password=self._password))
        self._token = response.token

    def _metadata(self) -> 'list[tuple[str, str]]':
        if self._token is not None:
            return [('token', self._token)]
        return []

    async def _call(self, func: Callable[..., Awaitable[T]],
                    request: Any) -> T:
        """Performs a unary call, renewing the auth token if expired."""
        if self._username is not None and self._token is None:
            await self._authenticate()

        try:
            return await func(request, metadata=self._metadata())
        except grpc.aio.AioRpcError as err:
            if (err.code() == grpc.StatusCode.UNAUTHENTICATED
                    and self._username is not None):
                logging.debug('etcd auth token expired, renewing')
                await self._authenticate()
                return await func(request, metadata=self._metadata())
            raise

    # -- KV ------------------------------------------------------------

    async def get(self, key: str) -> Optional[KeyValue]:
        response = await self._call(
            self._kv.Range, rpc_pb2.RangeRequest(key=key.encode()))
        if not response.kvs:
            return None
        return _to_keyvalue(response.kvs[0])

    async def _get_with_revision(
            self, key: str) -> 'tuple[Optional[KeyValue], int]':
        response = await self._call(
            self._kv.Range, rpc_pb2.RangeRequest(key=key.encode()))
        kv = _to_keyvalue(response.kvs[0]) if response.kvs else None
        return kv, response.header.revision

    async def get_prefix(self, prefix: str) -> 'dict[str, KeyValue]':
        response = await self._call(
            self._kv.Range,
            rpc_pb2.RangeRequest(key=prefix.encode(),
                                 range_end=prefix_range_end(prefix.encode())))
        return {kv.key.decode(): _to_keyvalue(kv) for kv in response.kvs}

    async def count_prefix(self, prefix: str) -> int:
        response = await self._call(
            self._kv.Range,
            rpc_pb2.RangeRequest(key=prefix.encode(),
                                 range_end=prefix_range_end(prefix.encode()),
                                 count_only=True))
        return response.count

    async def put(self, key: str, value: str, ttl: Optional[int] = None) -> int:
        lease_id = 0
        if ttl is not None:
            lease_id = await self._grant_lease(ttl)

        response = await self._call(
            self._kv.Put, rpc_pb2.PutRequest(key=key.encode(),
                                             value=value.encode(),
                                             lease=lease_id))
        return response.header.revision

    async def put_new(self, key: str, value: str,
                      ttl: Optional[int] = None) -> bool:
        lease_id = 0
        if ttl is not None:
            lease_id = await self._grant_lease(ttl)

        txn = rpc_pb2.TxnRequest(
            compare=[rpc_pb2.Compare(
                result=rpc_pb2.Compare.EQUAL,
                target=rpc_pb2.Compare.CREATE,
                key=key.encode(),
                create_revision=0)],
            success=[rpc_pb2.RequestOp(
                request_put=rpc_pb2.PutRequest(key=key.encode(),
                                               value=value.encode(),
                                               lease=lease_id))])
        response = await self._call(self._kv.Txn, txn)
        if not response.succeeded and lease_id:
            await self._revoke_lease(lease_id)
        return response.succeeded

    async def put_if_revision(self, key: str, value: str,
                              mod_revision: int) -> bool:
        txn = rpc_pb2.TxnRequest(
            compare=[rpc_pb2.Compare(
                result=rpc_pb2.Compare.EQUAL,
                target=rpc_pb2.Compare.MOD,
                key=key.encode(),
                mod_revision=mod_revision)],
            success=[rpc_pb2.RequestOp(
                request_put=rpc_pb2.PutRequest(key=key.encode(),
                                               value=value.encode()))])
        response = await self._call(self._kv.Txn, txn)
        return response.succeeded

    async def delete(self, key: str) -> bool:
        response = await self._call(
            self._kv.DeleteRange,
            rpc_pb2.DeleteRangeRequest(key=key.encode()))
        return response.deleted > 0

    async def delete_prefix(self, prefix: str) -> int:
        response = await self._call(
            self._kv.DeleteRange,
            rpc_pb2.DeleteRangeRequest(
                key=prefix.encode(),
                range_end=prefix_range_end(prefix.encode())))
        return response.deleted

    # -- Watch ---------------------------------------------------------

    async def _watch_until(self, key: str, start_revision: int,
                           accept: Callable[[Optional[KeyValue]], bool]
                           ) -> Optional[KeyValue]:
        """Watches a key from a revision until accept(kv) is satisfied.

        Handles compaction of the start revision by re-reading the key
        and re-watching from the current store revision.
        """
        while True:
            queue: asyncio.Queue[rpc_pb2.WatchRequest] = asyncio.Queue()
            await queue.put(rpc_pb2.WatchRequest(
                create_request=rpc_pb2.WatchCreateRequest(
                    key=key.encode(), start_revision=start_revision)))

            async def request_iter(
                    q: 'asyncio.Queue[rpc_pb2.WatchRequest]' = queue) -> Any:
                while True:
                    yield await q.get()

            call = self._watch.Watch(request_iter(),
                                     metadata=self._metadata())
            compacted = False
            try:
                async for response in call:
                    if response.compact_revision:
                        # Events before the compaction are lost: re-read
                        # the current state and watch from there
                        compacted = True
                        break
                    for event in response.events:
                        if event.type == kv_pb2.Event.DELETE:
                            candidate: Optional[KeyValue] = None
                        else:
                            candidate = _to_keyvalue(event.kv)
                        if accept(candidate):
                            return candidate
            finally:
                call.cancel()

            if not compacted:
                raise PcoccError(
                    f'Watch on key {key} ended unexpectedly')

            kv, revision = await self._get_with_revision(key)
            if accept(kv):
                return kv
            start_revision = revision + 1

    async def wait(self, key: str, timeout: Optional[float] = None) -> KeyValue:
        kv, revision = await self._get_with_revision(key)
        if kv is not None:
            return kv

        try:
            result = await asyncio.wait_for(
                self._watch_until(key, revision + 1,
                                  lambda kv: kv is not None),
                timeout)
        except asyncio.TimeoutError:
            raise KeyTimeoutError(key) from None

        assert result is not None
        return result

    async def wait_change(self, key: str, mod_revision: int,
                          timeout: Optional[float] = None) -> Optional[KeyValue]:
        kv = await self.get(key)
        if kv is None or kv.mod_revision > mod_revision:
            return kv

        try:
            return await asyncio.wait_for(
                self._watch_until(key, mod_revision + 1, lambda kv: True),
                timeout)
        except asyncio.TimeoutError:
            raise KeyTimeoutError(key) from None

    # -- Lease ---------------------------------------------------------

    async def _grant_lease(self, ttl: int) -> int:
        response = await self._call(self._lease.LeaseGrant,
                                    rpc_pb2.LeaseGrantRequest(TTL=ttl))
        if response.error:
            raise PcoccError(f'etcd lease error: {response.error}')

        lease_id = response.ID
        task = asyncio.ensure_future(self._keepalive_loop(lease_id,
                                                          response.TTL))
        self._keepalive_tasks[lease_id] = task
        return lease_id

    async def _revoke_lease(self, lease_id: int) -> None:
        task = self._keepalive_tasks.pop(lease_id, None)
        if task is not None:
            task.cancel()
        await self._call(self._lease.LeaseRevoke,
                         rpc_pb2.LeaseRevokeRequest(ID=lease_id))

    async def _keepalive_loop(self, lease_id: int, ttl: int) -> None:
        """Refreshes a lease at a third of its TTL until cancelled."""
        interval = max(ttl / 3.0, 1.0)
        try:
            while True:
                await asyncio.sleep(interval)
                call = self._lease.LeaseKeepAlive(
                    iter([rpc_pb2.LeaseKeepAliveRequest(ID=lease_id)]),
                    metadata=self._metadata())
                async for response in call:
                    if response.TTL == 0:
                        logging.warning('etcd lease %x expired', lease_id)
                        self._keepalive_tasks.pop(lease_id, None)
                        return
                    break
                call.cancel()
        except asyncio.CancelledError:
            pass
        except grpc.aio.AioRpcError as err:
            logging.warning('etcd lease keepalive failed: %s', err)

    # -- Auth administration --------------------------------------------

    async def auth_enable(self) -> None:
        await self._call(self._auth.AuthEnable, rpc_pb2.AuthEnableRequest())

    async def add_user(self, name: str, password: str) -> None:
        await self._call(self._auth.UserAdd,
                         rpc_pb2.AuthUserAddRequest(name=name,
                                                    password=password))

    async def delete_user(self, name: str) -> None:
        await self._call(self._auth.UserDelete,
                         rpc_pb2.AuthUserDeleteRequest(name=name))

    async def add_role(self, name: str) -> None:
        await self._call(self._auth.RoleAdd,
                         rpc_pb2.AuthRoleAddRequest(name=name))

    async def delete_role(self, name: str) -> None:
        await self._call(self._auth.RoleDelete,
                         rpc_pb2.AuthRoleDeleteRequest(role=name))

    async def grant_role(self, user: str, role: str) -> None:
        await self._call(self._auth.UserGrantRole,
                         rpc_pb2.AuthUserGrantRoleRequest(user=user,
                                                          role=role))

    async def grant_role_prefix_permission(self, role: str, prefix: str,
                                           perm_type:
                                           'auth_pb2.Permission.Type.ValueType'
                                           ) -> None:
        perm = auth_pb2.Permission(
            permType=perm_type,
            key=prefix.encode(),
            range_end=prefix_range_end(prefix.encode()))
        await self._call(
            self._auth.RoleGrantPermission,
            rpc_pb2.AuthRoleGrantPermissionRequest(name=role, perm=perm))

    # -- lifecycle -------------------------------------------------------

    async def close(self) -> None:
        for task in self._keepalive_tasks.values():
            task.cancel()
        self._keepalive_tasks.clear()
        await self._channel.close()
