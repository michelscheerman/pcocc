import pytest

from pcocc.batch.base import BatchManager
from pcocc.cluster import VM_SERIAL_PORTS, Cluster, InvalidClusterError, InvalidVMError
from pcocc.kvstore.memory import MemoryKeyStore


@pytest.fixture
def tpls(context, tmp_path):
    (tmp_path / 'resources.yaml').write_text(
        'default:\n  networks:\n    - nat\n  default: true\n'
        'ib-set:\n  networks:\n    - nat\n    - ib\n')
    (tmp_path / 'templates.yaml').write_text(
        'mytpl:\n  resource-set: default\n'
        'ibtpl:\n  resource-set: ib-set\n')

    context.rsets.load(str(tmp_path / 'resources.yaml'))
    context.tpls.load(str(tmp_path / 'templates.yaml'), 'user')
    return context.tpls


class FakeBatch(BatchManager):
    def __init__(self, rank_map):
        super().__init__(MemoryKeyStore(), 'alice')
        self.batchid = 100
        self.node_rank = 0
        self._rank_map = rank_map

    def get_host_rank(self, rank):
        return self._rank_map[rank]

    def get_rank_on_host(self, rank):
        host = self._rank_map[rank]
        return [r for r in range(rank + 1)
                if self._rank_map[r] == host].index(rank)


def test_single_template(tpls):
    cluster = Cluster(tpls, 'mytpl:3')

    assert cluster.vm_count() == 3
    assert [vm.rank for vm in cluster.vms] == [0, 1, 2]
    assert cluster.vms[0].name == 'vm0'
    assert cluster.vms[0].template.name == 'mytpl'
    assert cluster.resource_definition == 'default:3'
    assert cluster.vms[0].networks == ['nat']
    assert cluster.vms[0].serial_ports == VM_SERIAL_PORTS


def test_multi_template(tpls):
    cluster = Cluster(tpls, 'mytpl:2, ibtpl:1, mytpl')

    assert cluster.vm_count() == 4
    assert cluster.resource_definition == 'default:2,ib-set:1,default:1'
    assert cluster.vms[2].template.name == 'ibtpl'
    assert cluster.vms[3].template.name == 'mytpl'


def test_resource_only(tpls):
    cluster = Cluster(tpls, 'default:2', resource_only=True)
    assert cluster.vm_count() == 2
    assert cluster.vms[0].template.name == '___default'


@pytest.mark.parametrize('definition', ['unknown:2', 'mytpl:abc', ''])
def test_invalid_definitions(tpls, definition):
    with pytest.raises(InvalidClusterError):
        Cluster(tpls, definition)


def test_vm_list_bounds(tpls):
    cluster = Cluster(tpls, 'mytpl:2')
    with pytest.raises(InvalidVMError):
        _ = cluster.vms[5]


def test_vm_host_mapping(tpls):
    batch = FakeBatch([0, 0, 1])
    cluster = Cluster(tpls, 'mytpl:3', batchmgr=batch)

    assert cluster.vms[0].is_on_node()
    assert not cluster.vms[2].is_on_node()
    assert cluster.vms[2].get_host_rank() == 1
    assert cluster.vms[1].rank_on_host == 1

    vm = cluster.vms[0]
    vm.add_eth_if('nat', 'nat-tap0', '52:54:00:00:00:01', host_port='60222')
    vm.add_vfio_if('ib', '0000:81:00.1')
    assert vm.eth_ifs['nat']['host_port'] == '60222'
    assert vm.vfio_ifs['ib']['vf_name'] == '0000:81:00.1'
