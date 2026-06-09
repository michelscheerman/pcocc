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
"""Distributed key/value store interface.

Cross-node coordination happens through this layer (etcd v3 in
production, :class:`pcocc.kvstore.memory.MemoryKeyStore` in tests and
single-node mode). The semantics mirror what the legacy etcd v2 layer
provided: revisioned reads, compare-and-swap updates, blocking waits and
TTL (lease) keys.
"""
from collections.abc import Awaitable
from dataclasses import dataclass
from typing import Callable, Optional, TypeVar

T = TypeVar('T')

# An atom_update callback receives the current value (or None) and
# returns (new_value, result); the update is retried on write races.
AtomUpdateFunc = Callable[[Optional[str]], tuple[str, T]]


@dataclass
class KeyValue:
    key: str
    value: str
    create_revision: int
    mod_revision: int


class KeyStore:
    """Interface to the distributed key/value store."""

    async def get(self, key: str) -> Optional[KeyValue]:
        raise NotImplementedError

    async def get_prefix(self, prefix: str) -> dict[str, KeyValue]:
        raise NotImplementedError

    async def count_prefix(self, prefix: str) -> int:
        raise NotImplementedError

    async def put(self, key: str, value: str, ttl: Optional[int] = None) -> int:
        """Writes a key, returns the new mod revision."""
        raise NotImplementedError

    async def put_new(self, key: str, value: str,
                      ttl: Optional[int] = None) -> bool:
        """Writes a key only if it does not exist yet."""
        raise NotImplementedError

    async def put_if_revision(self, key: str, value: str,
                              mod_revision: int) -> bool:
        """Writes a key only if its current mod revision matches."""
        raise NotImplementedError

    async def delete(self, key: str) -> bool:
        raise NotImplementedError

    async def delete_prefix(self, prefix: str) -> int:
        raise NotImplementedError

    async def wait(self, key: str, timeout: Optional[float] = None) -> KeyValue:
        """Returns the key value, blocking until it exists.

        Raises :class:`pcocc.errors.KeyTimeoutError` on timeout.
        """
        raise NotImplementedError

    async def wait_change(self, key: str, mod_revision: int,
                          timeout: Optional[float] = None) -> Optional[KeyValue]:
        """Blocks until the key changes past the given revision.

        Returns the new value, or None if the key was deleted. Raises
        :class:`pcocc.errors.KeyTimeoutError` on timeout.
        """
        raise NotImplementedError

    async def atom_update(self, key: str, func: AtomUpdateFunc[T]) -> T:
        """Atomically updates a key with a compare-and-swap retry loop.

        ``func`` is called with the current value (None if the key does
        not exist) and must return ``(new_value, result)``. On a write
        race the read/compute/write cycle is retried.
        """
        while True:
            current = await self.get(key)
            old_value = current.value if current else None
            new_value, result = func(old_value)

            if current is None:
                if await self.put_new(key, new_value):
                    return result
            else:
                if await self.put_if_revision(key, new_value,
                                              current.mod_revision):
                    return result

    async def close(self) -> None:
        pass


KeyStoreFactory = Callable[[], Awaitable[KeyStore]]
