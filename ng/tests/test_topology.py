import pytest

from pcocc.errors import PcoccError
from pcocc.hypervisor.topology import (
    FakeTopology,
    HwlocTopology,
    group_cores_by_numa,
    split_emulator_cores,
)


def test_split_emulator_cores():
    assert split_emulator_cores([0, 1, 2, 3], 1) == ([0], [1, 2, 3])
    assert split_emulator_cores([0, 1], 0) == ([], [0, 1])


async def test_group_cores_by_numa():
    topology = FakeTopology({0: 0, 1: 0, 2: 1, 3: 1})
    groups = await group_cores_by_numa(topology, [0, 1, 2, 3])
    assert groups == {0: [0, 1], 1: [2, 3]}


async def test_hwloc_topology(fake_runner):
    fake_runner.respond(['hwloc-calc', 'Core:2'], stdout='1\n')
    fake_runner.respond(['hwloc-calc', 'Core:5'], stdout='')
    fake_runner.respond(['hwloc-calc', '--po', '-I', 'PU', 'Core:2'],
                        stdout='4,12\n')

    topology = HwlocTopology(fake_runner)

    assert await topology.core_numa_node(2) == 1
    # No NUMANode intersection (UMA machine): node 0
    assert await topology.core_numa_node(5) == 0
    # First PU of the core
    assert await topology.core_physical_pu(2) == '4'


async def test_hwloc_failure(fake_runner):
    fake_runner.respond(['hwloc-calc', 'Core:0'], returncode=1,
                        stderr='no topology')

    topology = HwlocTopology(fake_runner)
    with pytest.raises(PcoccError, match='NUMA node'):
        await topology.core_numa_node(0)
