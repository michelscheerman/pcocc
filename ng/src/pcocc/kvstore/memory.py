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
"""In-memory KeyStore used by tests and single-process setups.

Implements the full :class:`pcocc.kvstore.base.KeyStore` semantics
(revisions, CAS, waits, TTL expiry) so that concurrency-sensitive code
paths can be exercised without an etcd server.
"""
import asyncio
import time
from typing import Optional

from ..errors import KeyTimeoutError
from .base import KeyStore, KeyValue


class _Entry:
    __slots__ = ('create_revision', 'expires_at', 'mod_revision', 'value')

    def __init__(self, value: str, create_revision: int, mod_revision: int,
                 expires_at: Optional[float]):
        self.value = value
        self.create_revision = create_revision
        self.mod_revision = mod_revision
        self.expires_at = expires_at


class MemoryKeyStore(KeyStore):
    def __init__(self) -> None:
        self._data: dict[str, _Entry] = {}
        self._revision = 0
        # Created lazily: on Python 3.9 a Condition binds the running
        # event loop at construction time
        self._changed_cond: Optional[asyncio.Condition] = None

    @property
    def _changed(self) -> asyncio.Condition:
        if self._changed_cond is None:
            self._changed_cond = asyncio.Condition()
        return self._changed_cond

    def _expire(self) -> None:
        now = time.monotonic()
        for key in [k for k, e in self._data.items()
                    if e.expires_at is not None and e.expires_at <= now]:
            del self._data[key]

    def _kv(self, key: str) -> Optional[KeyValue]:
        entry = self._data.get(key)
        if entry is None:
            return None
        return KeyValue(key, entry.value, entry.create_revision,
                        entry.mod_revision)

    async def _notify(self) -> None:
        async with self._changed:
            self._changed.notify_all()

    async def get(self, key: str) -> Optional[KeyValue]:
        self._expire()
        return self._kv(key)

    async def get_prefix(self, prefix: str) -> dict[str, KeyValue]:
        self._expire()
        result = {}
        for key in self._data:
            if key.startswith(prefix):
                kv = self._kv(key)
                assert kv is not None
                result[key] = kv
        return result

    async def count_prefix(self, prefix: str) -> int:
        return len(await self.get_prefix(prefix))

    async def put(self, key: str, value: str, ttl: Optional[int] = None) -> int:
        self._expire()
        self._revision += 1
        old = self._data.get(key)
        create_rev = old.create_revision if old else self._revision
        expires_at = time.monotonic() + ttl if ttl is not None else None
        self._data[key] = _Entry(value, create_rev, self._revision, expires_at)
        await self._notify()
        return self._revision

    async def put_new(self, key: str, value: str,
                      ttl: Optional[int] = None) -> bool:
        self._expire()
        if key in self._data:
            return False
        await self.put(key, value, ttl)
        return True

    async def put_if_revision(self, key: str, value: str,
                              mod_revision: int) -> bool:
        self._expire()
        entry = self._data.get(key)
        if entry is None or entry.mod_revision != mod_revision:
            return False
        await self.put(key, value)
        return True

    async def delete(self, key: str) -> bool:
        self._expire()
        if key not in self._data:
            return False
        del self._data[key]
        self._revision += 1
        await self._notify()
        return True

    async def delete_prefix(self, prefix: str) -> int:
        self._expire()
        keys = [k for k in self._data if k.startswith(prefix)]
        for key in keys:
            del self._data[key]
        if keys:
            self._revision += 1
            await self._notify()
        return len(keys)

    async def wait(self, key: str, timeout: Optional[float] = None) -> KeyValue:
        async def _wait() -> KeyValue:
            while True:
                kv = await self.get(key)
                if kv is not None:
                    return kv
                async with self._changed:
                    await self._changed.wait()

        try:
            return await asyncio.wait_for(_wait(), timeout)
        except asyncio.TimeoutError:
            raise KeyTimeoutError(key) from None

    async def wait_change(self, key: str, mod_revision: int,
                          timeout: Optional[float] = None) -> Optional[KeyValue]:
        async def _wait() -> Optional[KeyValue]:
            while True:
                kv = await self.get(key)
                if kv is None or kv.mod_revision > mod_revision:
                    return kv
                async with self._changed:
                    await self._changed.wait()

        try:
            return await asyncio.wait_for(_wait(), timeout)
        except asyncio.TimeoutError:
            raise KeyTimeoutError(key) from None
