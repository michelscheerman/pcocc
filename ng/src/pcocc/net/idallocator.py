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
"""Cluster-wide unique id allocation through the key/value store.

Used to share network resources such as VXLAN tunnel keys or Infiniband
pkeys between jobs. The allocation state lives under a global key as a
list of ``{pkey_index, batchid}`` records (the field name is kept for
compatibility with state written by legacy pcocc).
"""
import logging
import os
from typing import Optional

import yaml

from ..batch.base import BatchManager
from ..errors import PcoccError

COLL_TIMEOUT_S = 30.0


class IDAllocator:
    def __init__(self, batchmgr: BatchManager, key_path: str, num_ids: int):
        if num_ids <= 0:
            raise ValueError(f'Invalid allocator maximum count: {num_ids}')

        self.batchmgr = batchmgr
        self.num_ids = num_ids
        self.key_path = key_path

    async def alloc_one(self) -> int:
        return (await self.alloc(1))[0]

    async def coll_alloc_one(self, master: int, key: str,
                             timeout: float = COLL_TIMEOUT_S) -> int:
        return (await self.coll_alloc(1, master, key, timeout))[0]

    async def free_one(self, old_id: int) -> None:
        await self.free([old_id])

    async def alloc(self, count: int) -> list[int]:
        # Ids owned by completed jobs are garbage collected on the fly
        try:
            active_jobs: Optional[list[int]] = \
                await self.batchmgr.list_all_jobs()
        except PcoccError:
            active_jobs = None

        def do_alloc(state: Optional[str]) -> tuple[str, list[int]]:
            return self._do_alloc_ids(count, active_jobs, state)

        return await self.batchmgr.atom_update_key('global', self.key_path,
                                                   do_alloc)

    async def coll_alloc(self, count: int, master: int, key: str,
                         timeout: float = COLL_TIMEOUT_S) -> list[int]:
        """Master allocates the ids and broadcasts them to other nodes."""
        coll_path = os.path.join('coll_alloc', self.key_path, key)

        if self.batchmgr.node_rank == master:
            ids = await self.alloc(count)
            await self.batchmgr.write_key('cluster', coll_path,
                                          yaml.dump(ids))
        else:
            data = await self.batchmgr.read_key('cluster', coll_path,
                                                blocking=True,
                                                timeout=timeout)
            assert data is not None
            ids = yaml.safe_load(data)

        return ids

    async def free(self, ids: list[int]) -> None:
        def do_free(state: Optional[str]) -> tuple[str, None]:
            return self._do_free_ids(ids, state)

        await self.batchmgr.atom_update_key('global', self.key_path, do_free)

    def _do_free_ids(self, id_indexes: list[int],
                     state: Optional[str]) -> tuple[str, None]:
        id_alloc_state = self._load_state(state)
        batchid = self.batchmgr.batchid

        id_alloc_state = [allocated_id for allocated_id in id_alloc_state
                          if allocated_id['batchid'] != batchid
                          or allocated_id['pkey_index'] not in id_indexes]

        return yaml.dump(id_alloc_state), None

    def _do_alloc_ids(self, count: int, active_jobs: Optional[list[int]],
                      state: Optional[str]) -> tuple[str, list[int]]:
        id_alloc_state = self._load_state(state)

        # Cleanup ids held by completed jobs
        if active_jobs is not None:
            num_ids_preclean = len(id_alloc_state)
            id_alloc_state = [pk for pk in id_alloc_state
                              if int(pk['batchid']) in active_jobs]
            stray_ids = num_ids_preclean - len(id_alloc_state)
            if stray_ids > 0:
                logging.warning('Found %s leftover ids, cleaning up',
                                stray_ids)

        if len(id_alloc_state) + count > self.num_ids:
            raise PcoccError(f'Not enough free ids in {self.key_path}')

        # Fill the holes in the allocated id space in increasing order
        id_indexes = []
        i = 0
        remaining = count
        for allocated_id in sorted(id_alloc_state,
                                   key=lambda x: x['pkey_index']):
            while i < allocated_id['pkey_index'] and remaining > 0:
                id_indexes.append(i)
                i += 1
                remaining -= 1

            if remaining == 0:
                break

            i += 1
        else:
            id_indexes += list(range(i, i + remaining))

        for new_id in id_indexes:
            id_alloc_state.append({'pkey_index': new_id,
                                   'batchid': self.batchmgr.batchid})

        return yaml.dump(id_alloc_state), id_indexes

    @staticmethod
    def _load_state(state: Optional[str]) -> list[dict]:
        if not state:
            return []

        loaded = yaml.safe_load(state)
        if not isinstance(loaded, list):
            raise PcoccError('Invalid id allocation state')
        return loaded
