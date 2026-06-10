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
"""Host CPU/NUMA topology behind a fakeable interface (hwloc)."""
from typing import Optional

from ..errors import CommandError, PcoccError
from ..util.proc import CommandRunner


class TopologyProvider:
    """Interface to the host topology."""

    async def core_numa_node(self, core_id: int) -> int:
        """Returns the NUMA node a core belongs to."""
        raise NotImplementedError

    async def core_physical_pu(self, core_id: int) -> str:
        """Returns the first physical PU index of a core."""
        raise NotImplementedError


class HwlocTopology(TopologyProvider):
    def __init__(self, runner: CommandRunner,
                 cache_args: Optional[list[str]] = None):
        self._runner = runner
        self._cache_args = cache_args or []

    async def core_numa_node(self, core_id: int) -> int:
        try:
            result = await self._runner.run(
                ['hwloc-calc', f'Core:{core_id}', '-I', 'NUMANode',
                 *self._cache_args])
        except CommandError as err:
            raise PcoccError(
                'unable to compute NUMA node: ' + str(err)) from None

        try:
            return int(result.stdout.strip())
        except ValueError:
            # The core does not intersect any NUMANode: UMA machine
            return 0

    async def core_physical_pu(self, core_id: int) -> str:
        result = await self._runner.run(
            ['hwloc-calc', '--po', '-I', 'PU', f'Core:{core_id}',
             *self._cache_args])
        return result.stdout.strip().split(',')[0]


class FakeTopology(TopologyProvider):
    """Static topology for tests: cores spread over the given nodes."""

    def __init__(self, numa_of_core: dict[int, int]):
        self.numa_of_core = numa_of_core

    async def core_numa_node(self, core_id: int) -> int:
        return self.numa_of_core.get(core_id, 0)

    async def core_physical_pu(self, core_id: int) -> str:
        return str(core_id)


def split_emulator_cores(coreset: list[int],
                         emulator_cores: int) -> tuple[list[int], list[int]]:
    """Reserves the first cores of the allocation for the emulator."""
    return list(coreset[:emulator_cores]), list(coreset[emulator_cores:])


async def group_cores_by_numa(provider: TopologyProvider,
                              coreset: list[int]) -> dict[int, list[int]]:
    """Groups a coreset by NUMA node."""
    result: dict[int, list[int]] = {}
    for core in coreset:
        node = await provider.core_numa_node(core)
        result.setdefault(node, []).append(core)
    return result
