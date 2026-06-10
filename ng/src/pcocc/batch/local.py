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
"""Standalone (no Slurm) batch manager for single-node, single-VM jobs.

Job ids are allocated atomically through the key/value store; running
jobs maintain a heartbeat lease so that stale entries can be detected
and cleaned up.
"""
import datetime
import re
import socket
import time
from typing import Optional

import pydantic
import yaml

from ..errors import AllocationError, BatchError, InvalidJobError
from ..kvstore.base import KeyStore
from .base import BatchManager, ProcessType

JOB_ALLOCATION_KEY = 'public/batch-local/job_allocation_state'
HEARTBEAT_DIR = 'batch-local/heartbeat'
HEARTBEAT_TTL = 60

# Jobs younger than this are always considered alive, leaving them time
# to publish their first heartbeat
JOB_GRACE_TIME_S = 5


class LocalJobRecord(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra='forbid')

    batchname: str
    definition: str
    uuid: str
    user: str
    host: str
    start: float


class LocalJobState(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(extra='forbid')

    jobs: dict[str, LocalJobRecord] = {}
    next_batchid: int = 1


def _validate_job_state(state: Optional[str]) -> LocalJobState:
    if state is None:
        return LocalJobState()
    try:
        return LocalJobState.model_validate(yaml.safe_load(state))
    except (yaml.YAMLError, pydantic.ValidationError) as err:
        raise BatchError(f'Invalid local job allocation state: {err}') from None


def _dump_job_state(state: LocalJobState) -> str:
    return yaml.safe_dump(state.model_dump())


class LocalManager(BatchManager):
    def __init__(self, kvstore: KeyStore, batchuser: str,
                 proc_type: ProcessType = ProcessType.USER,
                 hostname: Optional[str] = None):
        super().__init__(kvstore, batchuser)
        self.proc_type = proc_type
        self.hostname = (hostname
                         or socket.gethostname().split('.')[0])
        self.node_rank = 0

    # -- job allocation ----------------------------------------------------

    @staticmethod
    def _validate_jobname(batchname: str) -> None:
        if not re.match('[a-zA-Z0-9_-]+', batchname):
            raise InvalidJobError(
                f'Invalid characters in job name {batchname}')

    async def alloc_job(self, batchname: str, uuid: str,
                        definition: str) -> int:
        """Atomically allocates a job id for this user and host."""
        self._validate_jobname(batchname)

        def do_alloc(state_str: Optional[str]) -> 'tuple[str, int]':
            state = _validate_job_state(state_str)

            for batchid, job in state.jobs.items():
                if job.uuid == uuid:
                    raise AllocationError(
                        f'uuid {uuid} already in use by job {batchid} '
                        f'on host {job.host}')
                if (job.user == self.batchuser
                        and job.batchname == batchname
                        and job.host == self.hostname):
                    raise AllocationError(
                        f'Jobname {batchname} already in use by job '
                        f'{batchid} on host {job.host}')

            new_batchid = state.next_batchid
            state.next_batchid = new_batchid + 1
            state.jobs[str(new_batchid)] = LocalJobRecord(
                batchname=batchname,
                definition=definition,
                uuid=uuid,
                user=self.batchuser,
                host=self.hostname,
                start=time.time())

            return _dump_job_state(state), new_batchid

        self.batchid = await self.atom_update_key('global',
                                                  JOB_ALLOCATION_KEY,
                                                  do_alloc)
        return self.batchid

    async def free_job(self, uuid: str) -> LocalJobRecord:
        """Atomically releases the job owning the given uuid."""
        def do_free(state_str: Optional[str]) -> 'tuple[str, LocalJobRecord]':
            state = _validate_job_state(state_str)

            for batchid, job in state.jobs.items():
                if job.uuid == uuid:
                    record = state.jobs.pop(batchid)
                    return _dump_job_state(state), record

            raise AllocationError(f'Unable to find job with uuid {uuid}')

        return await self.atom_update_key('global', JOB_ALLOCATION_KEY,
                                          do_free)

    async def _job_records(self) -> dict[str, LocalJobRecord]:
        state = _validate_job_state(
            await self.read_key('global', JOB_ALLOCATION_KEY))
        return state.jobs

    # -- heartbeats -----------------------------------------------------------

    async def update_heartbeat(self, ttl: int = HEARTBEAT_TTL) -> None:
        self._only_in_a_job()
        await self.write_ttl('global/user',
                             f'{HEARTBEAT_DIR}/{self.batchid}', '', ttl)

    async def _list_alive_jobs(self) -> list[int]:
        alive = []
        for name in await self.read_dir('global/user', HEARTBEAT_DIR):
            try:
                alive.append(int(name))
            except ValueError:
                continue
        return alive

    # -- job discovery ----------------------------------------------------------

    async def job_details_map(self, include_expired: bool = False
                              ) -> dict[int, LocalJobRecord]:
        """Jobs which are alive (or all with include_expired)."""
        jobs = await self._job_records()
        alive = await self._list_alive_jobs()

        result = {}
        for batchid_str, job in jobs.items():
            batchid = int(batchid_str)
            if (include_expired
                    or job.user != self.batchuser
                    or time.time() - job.start < JOB_GRACE_TIME_S
                    or batchid in alive):
                result[batchid] = job
        return result

    async def list_all_jobs(self) -> list[int]:
        return list(await self.job_details_map())

    async def get_job_details(self,
                              user: Optional[str] = None) -> list[dict]:
        details = []
        for batchid, job in (await self.job_details_map()).items():
            if user and job.user != user:
                continue

            elapsed = int(time.time() - job.start)
            details.append({'batchid': str(batchid),
                            'user': job.user,
                            'exectime':
                                str(datetime.timedelta(seconds=elapsed)),
                            'timelimit': 'N/A',
                            'partition': 'N/A',
                            'node_count': job.host,
                            'state': job.host,
                            'jobname': job.batchname})
        return details

    async def find_job_by_name(self, user: str, batchname: str,
                               host: Optional[str] = None) -> int:
        jobs = await self._job_records()

        batchids = []
        hosts = []
        for batchid_str, job in jobs.items():
            if job.user != user or job.batchname != batchname:
                continue
            if host:
                if job.host == host:
                    return int(batchid_str)
            elif job.host == self.hostname:
                return int(batchid_str)
            else:
                batchids.append(int(batchid_str))
                hosts.append(job.host)

        if not batchids:
            raise InvalidJobError('no valid match for name ' + batchname)

        if len(batchids) > 1:
            raise InvalidJobError(
                'name {} is ambiguous (exists on {})'.format(
                    batchname, ', '.join(hosts)))

        return batchids[0]

    async def job_definition(self, batchid: int) -> str:
        jobs = await self._job_records()
        try:
            return jobs[str(batchid)].definition
        except KeyError:
            raise InvalidJobError(
                f'no job record for batchid {batchid}') from None

    # -- job environment -------------------------------------------------------

    def vm_count(self) -> int:
        return 1

    @property
    def task_rank(self) -> int:
        return 0

    def get_host_rank(self, rank: int) -> int:
        return 0

    def get_rank_on_host(self, rank: int) -> int:
        return rank
