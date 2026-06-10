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
"""Slurm batch manager.

Job state is discovered through the SLURM_* environment variables when
inside an allocation, and through squeue/scontrol otherwise. The VM
rank to host mapping is computed at resource allocation time and shared
through the key/value store for later pcocc commands.
"""
import logging
import re
import socket
from collections.abc import Mapping
from typing import Optional

import yaml

from ..errors import BatchError, CommandError, InvalidJobError
from ..kvstore.base import KeyStore
from ..util.proc import CommandRunner
from .base import BatchManager, ProcessType

SQUEUE_DETAILS_FORMAT = '%A %u %M %l %P %D %t %j'


def parse_tasks_per_node(tasks_per_node: str) -> list[int]:
    """Expands SLURM_TASKS_PER_NODE ("2(x3),1") into a rank map.

    The result maps each task rank to its host index.
    """
    rank_map = []
    node_index = 0

    for node_def in tasks_per_node.split(','):
        match = re.search(r'(\d+)\(x(\d+)\)', node_def)
        if match:
            ntasks = int(match.group(1))
            nnodes = int(match.group(2))
        else:
            ntasks = int(node_def)
            nnodes = 1

        for _ in range(nnodes):
            rank_map.extend([node_index] * ntasks)
            node_index += 1

    return rank_map


def expand_nodeset(nodeset: str) -> list[str]:
    """Expands a Slurm nodeset ("node[1-3,05],login0") into host names."""
    hosts = []

    # Split on commas which are not inside brackets
    parts = re.findall(r'[^,\[]+(?:\[[^\]]*\])?[^,]*', nodeset)
    for part in parts:
        part = part.strip()
        if not part:
            continue

        match = re.match(r'^(.*?)\[([^\]]+)\](.*)$', part)
        if not match:
            hosts.append(part)
            continue

        prefix, ranges, suffix = match.groups()
        for item in ranges.split(','):
            if '-' in item:
                start, end = item.split('-', 1)
                width = len(start) if start.startswith('0') else 0
                for i in range(int(start), int(end) + 1):
                    hosts.append(f'{prefix}{str(i).zfill(width)}{suffix}')
            else:
                hosts.append(f'{prefix}{item}{suffix}')

    return hosts


def parse_mem_per_core(scontrol_output: str, num_cores: int) -> int:
    """Extracts the memory allocated per core in MB from scontrol output."""
    # First, assume the memory was specified on a per cpu basis:
    match = re.search(r'MinMemoryCPU=(\d+)M', scontrol_output)
    if match:
        return int(match.group(1))

    match = re.search(r'MinMemoryCPU=(\d+)G', scontrol_output)
    if match:
        return int(match.group(1)) * 1024

    # Else, try a per node basis:
    match = re.search(r'MinMemoryNode=(\d+)M', scontrol_output)
    if match:
        return int(match.group(1)) // num_cores

    match = re.search(r'MinMemoryNode=(\d+)G', scontrol_output)
    if match:
        return int(match.group(1)) * 1024 // num_cores

    raise BatchError('Failed to read memory per core')


class SlurmManager(BatchManager):
    def __init__(self, kvstore: KeyStore, runner: CommandRunner,
                 batchuser: str,
                 proc_type: ProcessType = ProcessType.USER,
                 env: Optional[Mapping[str, str]] = None,
                 hostname: Optional[str] = None,
                 batch_args: Optional[list[str]] = None):
        super().__init__(kvstore, batchuser)
        self.runner = runner
        self.proc_type = proc_type
        self.env: Mapping[str, str] = env if env is not None else {}
        self.hostname = (hostname
                         or socket.gethostname().split('.')[0])
        self.batch_args = batch_args or []

        self.nodeset: list[str] = []
        self._rank_map: list[int] = []

    @classmethod
    async def create(cls, kvstore: KeyStore, runner: CommandRunner,
                     batchuser: str,
                     proc_type: ProcessType = ProcessType.USER,
                     batchid: Optional[int] = None,
                     batchname: Optional[str] = None,
                     default_batchname: Optional[str] = None,
                     env: Optional[Mapping[str, str]] = None,
                     hostname: Optional[str] = None,
                     batch_args: Optional[list[str]] = None
                     ) -> 'SlurmManager':
        """Builds a manager attached to a job resolved from the
        explicit id or name, the environment, or the default name."""
        self = cls(kvstore, runner, batchuser, proc_type, env, hostname,
                   batch_args)

        if batchid:
            self.batchid = batchid
        elif batchname:
            self.batchid = await self.find_job_by_name(batchuser, batchname)
        elif 'SLURM_JOB_ID' in self.env:
            self.batchid = int(self.env['SLURM_JOB_ID'])
        elif default_batchname:
            try:
                self.batchid = await self.find_job_by_name(batchuser,
                                                           default_batchname)
            except InvalidJobError:
                pass

        if not self.in_a_job or proc_type == ProcessType.OTHER:
            # Not related to a job, no need to initialize job state
            return self

        await self._init_job_state()
        return self

    async def _init_job_state(self) -> None:
        # Inside the allocation the nodelist comes from the environment,
        # otherwise query it with squeue
        if ('SLURM_NODELIST' in self.env and
                self.batchid == int(self.env.get('SLURM_JOB_ID', '0'))):
            self.nodeset = expand_nodeset(self.env['SLURM_NODELIST'])
        else:
            try:
                result = await self.runner.run(
                    ['squeue', '-j', str(self.batchid),
                     '-u', self.batchuser, '-h', '-o', '%N'])
            except CommandError:
                raise InvalidJobError(
                    f'no valid match for id {self.batchid}') from None

            self.nodeset = expand_nodeset(result.stdout.strip())
            if not self.nodeset:
                raise InvalidJobError(
                    f'no valid match for id {self.batchid}')

        # Compute the rank of our node among the allocated nodes
        self.node_rank = -1
        for i, node in enumerate(self.nodeset):
            if node == self.hostname:
                self.node_rank = i
                break

        # The batch manager handles VM placement: the rank map is built
        # at resource allocation time and stored for later commands
        if self.proc_type in (ProcessType.SETUP, ProcessType.LAUNCHER,
                              ProcessType.HYPERVISOR):
            await self._build_rank_map()
        else:
            await self._load_rank_map()

    # -- job discovery ----------------------------------------------------

    async def find_job_by_name(self, user: str, batchname: str,
                               host: Optional[str] = None) -> int:
        """Returns a jobid matching a user and job name.

        There must be one and only one job matching the criteria.
        """
        cmd = ['squeue', '-n', batchname, '-u', user, '-h', '-o', '%i']
        if host:
            cmd += ['-w', host]

        try:
            result = await self.runner.run(cmd)
        except CommandError:
            raise InvalidJobError(
                'no valid match for name ' + batchname) from None

        output = result.stdout.strip()
        if not output:
            raise InvalidJobError('no valid match for name ' + batchname)

        try:
            return int(output)
        except ValueError:
            raise InvalidJobError(
                f'name {batchname} is ambiguous') from None

    async def list_all_jobs(self) -> list[int]:
        try:
            result = await self.runner.run(['squeue', '-ho', '%A'])
        except CommandError as err:
            raise BatchError(
                'Unable to retrieve SLURM job list: ' + str(err)) from None

        return [int(j) for j in result.stdout.split()]

    async def get_job_details(self,
                              user: Optional[str] = None) -> list[dict]:
        # pcocc jobs are those with state in the key/value store
        candidates = set()
        for path in await self.kvstore.get_prefix('/pcocc/cluster/'):
            name = path[len('/pcocc/cluster/'):].split('/', 1)[0]
            try:
                candidates.add(int(name))
            except ValueError:
                pass

        if not candidates:
            return []

        user_filter = ['-u', user] if user else []
        try:
            result = await self.runner.run(
                ['squeue', *user_filter, '-ho', SQUEUE_DETAILS_FORMAT])
        except CommandError as err:
            raise BatchError(
                'Unable to retrieve SLURM job list: ' + str(err)) from None

        details = []
        for line in result.stdout.split('\n'):
            if not line.strip():
                continue
            entry = line.split()
            try:
                parsed_entry = {'batchid': int(entry[0]),
                                'user': entry[1],
                                'exectime': entry[2],
                                'timelimit': entry[3],
                                'partition': entry[4],
                                'node_count': int(entry[5]),
                                'state': entry[6],
                                'jobname': ' '.join(entry[7:])}
            except (IndexError, ValueError):
                logging.error('Skipping unexpected slurm output: %s', line)
                continue

            if user and parsed_entry['user'] != user:
                continue
            if parsed_entry['batchid'] not in candidates:
                continue

            details.append(parsed_entry)

        return details

    # -- rank map -----------------------------------------------------------

    async def _build_rank_map(self) -> None:
        self._only_in_a_job()
        assert not self._rank_map

        self._rank_map = parse_tasks_per_node(
            self.env['SLURM_TASKS_PER_NODE'])

        if self.proc_type == ProcessType.SETUP and self.node_rank == 0:
            await self.write_key('cluster', 'rank_map',
                                 yaml.dump(self._rank_map))

    async def _load_rank_map(self) -> None:
        if self._rank_map:
            raise BatchError('Rank map was already loaded')

        data = await self.read_key('cluster', 'rank_map', blocking=True,
                                   timeout=30)
        if not data:
            raise BatchError('Unable to load rank map')

        self._rank_map = yaml.safe_load(data)

    def vm_count(self) -> int:
        return len(self._rank_map)

    def get_host_rank(self, rank: int) -> int:
        self._only_in_a_job()
        return self._rank_map[rank]

    def get_rank_on_host(self, rank: int) -> int:
        self._only_in_a_job()
        host_rank = self._rank_map[rank]
        rank_on_host = 0

        while (rank - rank_on_host >= 0 and
               self._rank_map[rank - rank_on_host] == host_rank):
            rank_on_host += 1

        return rank_on_host - 1

    # -- job environment ------------------------------------------------------

    @property
    def task_rank(self) -> int:
        """Rank of the current process in the SLURM job (hypervisor only)."""
        self._only_in_a_job()
        return int(self.env['SLURM_PROCID'])

    @property
    def num_cores(self) -> int:
        """Number of cores allocated per task (hypervisor only)."""
        self._only_in_a_job()
        try:
            return int(self.env['SLURM_CPUS_PER_TASK'])
        except KeyError:
            # Not defined when not provided explicitly
            return 1

    @property
    def num_nodes(self) -> int:
        self._only_in_a_job()
        return len(self.nodeset)

    @property
    def cluster_definition(self) -> str:
        """The cluster definition passed to the SPANK plugin (setup only)."""
        self._only_in_a_job()
        return self.env['SPANK_PCOCC_SETUP']

    async def mem_per_core(self) -> int:
        """Memory allocated per core in MB."""
        self._only_in_a_job()
        result = await self.runner.run(
            ['scontrol', 'show', f'jobid={self.batchid}'])
        return parse_mem_per_core(result.stdout, self.num_cores)

    # -- command construction -------------------------------------------------

    def run_argv(self, run_opt: list[str], resource_definition: str,
                 cmd: list[str]) -> list[str]:
        """Builds the srun command line launching the VM tasks."""
        return ['srun', *run_opt, '--vm', resource_definition, *cmd]

    def alloc_argv(self, alloc_opt: list[str], cmd: list[str]) -> list[str]:
        """Builds the salloc command line for an interactive job."""
        return ['salloc', *self.batch_args, *alloc_opt, *cmd]

    def batch_argv(self, alloc_opt: list[str], script: str) -> list[str]:
        """Builds the sbatch command line for a batch job."""
        return ['sbatch', '-J', 'pcocc', '--signal', '15',
                *self.batch_args, *alloc_opt, script]
