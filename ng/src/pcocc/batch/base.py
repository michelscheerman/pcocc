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
"""Batch manager interface.

A batch manager abstracts the batch scheduling environment (Slurm, or a
standalone node) and binds the scoped key/value namespaces to the
underlying :class:`pcocc.kvstore.base.KeyStore`.
"""
import enum
from typing import Optional, TypeVar

from ..errors import NoJobError
from ..kvstore.base import AtomUpdateFunc, KeyStore, KeyValue
from . import keys

T = TypeVar('T')


class ProcessType(enum.Enum):
    """Type of process wrt batch management."""
    USER = 'user'              # CLI invoked by a user
    SETUP = 'setup'            # privileged node setup (SPANK plugin)
    LAUNCHER = 'launcher'      # job launcher process
    HYPERVISOR = 'hypervisor'  # per-VM hypervisor task
    OTHER = 'other'            # not related to any job


class BatchManager:
    """Common functionality for batch managers.

    Subclasses must set ``batchid`` (0 when not attached to a job),
    ``batchuser`` and ``node_rank`` and implement the job-related
    methods.
    """

    def __init__(self, kvstore: KeyStore, batchuser: str):
        self.kvstore = kvstore
        self.batchuser = batchuser
        self.batchid = 0
        self.node_rank = -1

    # -- scoped key/value API -------------------------------------------

    def _path(self, scope: str, key: str, user: Optional[str] = None,
              batchid: Optional[int] = None) -> str:
        """Resolves a scoped key, inferring user and job id as needed."""
        if user is None and keys.is_user_scope(scope):
            user = self.batchuser
        if batchid is None and keys.is_cluster_scope(scope):
            self._only_in_a_job()
            batchid = self.batchid
        return keys.key_path(scope, key, user, batchid)

    async def read_key(self, scope: str, key: str, blocking: bool = False,
                       timeout: Optional[float] = None,
                       user: Optional[str] = None,
                       batchid: Optional[int] = None) -> Optional[str]:
        """Reads a key, optionally blocking until it exists."""
        path = self._path(scope, key, user, batchid)
        if blocking:
            kv = await self.kvstore.wait(path, timeout)
            return kv.value

        result = await self.kvstore.get(path)
        return result.value if result else None

    async def read_key_index(self, scope: str, key: str,
                             user: Optional[str] = None,
                             batchid: Optional[int] = None
                             ) -> 'tuple[Optional[str], int]':
        path = self._path(scope, key, user, batchid)
        kv = await self.kvstore.get(path)
        if kv is None:
            return None, 0
        return kv.value, kv.mod_revision

    async def write_key(self, scope: str, key: str, value: str) -> int:
        return await self.kvstore.put(self._path(scope, key), value)

    async def write_key_new(self, scope: str, key: str, value: str) -> bool:
        return await self.kvstore.put_new(self._path(scope, key), value)

    async def write_key_index(self, scope: str, key: str, value: str,
                              index: int) -> bool:
        return await self.kvstore.put_if_revision(self._path(scope, key),
                                                  value, index)

    async def write_ttl(self, scope: str, key: str, value: str,
                        ttl: int) -> int:
        return await self.kvstore.put(self._path(scope, key), value, ttl=ttl)

    async def atom_update_key(self, scope: str, key: str,
                              func: AtomUpdateFunc[T]) -> T:
        return await self.kvstore.atom_update(self._path(scope, key), func)

    async def delete_key(self, scope: str, key: str) -> bool:
        return await self.kvstore.delete(self._path(scope, key))

    async def delete_dir(self, scope: str, key: str) -> int:
        path = self._path(scope, key)
        deleted = await self.kvstore.delete_prefix(path + '/')
        if await self.kvstore.delete(path):
            deleted += 1
        return deleted

    async def read_dir(self, scope: str, key: str,
                       user: Optional[str] = None,
                       batchid: Optional[int] = None
                       ) -> dict[str, KeyValue]:
        """Reads all keys under a directory, keyed by relative path."""
        path = self._path(scope, key, user, batchid)
        kvs = await self.kvstore.get_prefix(path + '/')
        return {k[len(path) + 1:]: v for k, v in kvs.items()}

    async def wait_key(self, scope: str, key: str,
                       timeout: Optional[float] = None,
                       user: Optional[str] = None,
                       batchid: Optional[int] = None) -> str:
        kv = await self.kvstore.wait(self._path(scope, key, user, batchid),
                                     timeout)
        return kv.value

    # -- job management ---------------------------------------------------

    @property
    def in_a_job(self) -> bool:
        return self.batchid != 0

    def _only_in_a_job(self) -> None:
        if not self.in_a_job:
            raise NoJobError()

    def vm_count(self) -> int:
        raise NotImplementedError

    @property
    def task_rank(self) -> int:
        """Rank of the current process in the job (hypervisor only)."""
        raise NotImplementedError

    @property
    def num_cores(self) -> int:
        """Number of cores allocated per task."""
        raise NotImplementedError

    def get_host_rank(self, rank: int) -> int:
        """Rank of the host where the specified task rank runs."""
        raise NotImplementedError

    def get_rank_on_host(self, rank: int) -> int:
        """Relative rank of the specified task rank on its host."""
        raise NotImplementedError

    def is_rank_local(self, rank: int) -> bool:
        return self.get_host_rank(rank) == self.node_rank

    async def find_job_by_name(self, user: str, batchname: str,
                               host: Optional[str] = None) -> int:
        """Returns the job id matching a user and job name."""
        raise NotImplementedError

    async def list_all_jobs(self) -> 'list[int]':
        """Returns the job ids of all jobs (including non-pcocc jobs)."""
        raise NotImplementedError

    async def get_job_details(self,
                              user: Optional[str] = None) -> 'list[dict]':
        """Returns display details for pcocc jobs."""
        raise NotImplementedError
