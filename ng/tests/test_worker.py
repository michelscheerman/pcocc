"""End-to-end test of the Ethernet node setup orchestration.

A 4-VM cluster spans two nodes; the test drives alloc/free/load on the
master node with the fake runner and asserts the devices, flows, NAT
rules and published state, mirroring the legacy test_ethnetwork.py
scenario.
"""
import collections

import pytest
import yaml

from pcocc.batch.base import BatchManager
from pcocc.cluster import Cluster
from pcocc.config.models import EthernetSettings
from pcocc.kvstore.memory import MemoryKeyStore
from pcocc.net.ethernet import NetworkPlan
from pcocc.net.tracker import Tracker
from pcocc.net.worker import EthNetworkWorker


class FakeBatch(BatchManager):
    def __init__(self, rank_map):
        super().__init__(MemoryKeyStore(), 'alice')
        self.batchid = 100
        self.node_rank = 0
        self._rank_map = rank_map

    def get_host_rank(self, rank):
        return self._rank_map[rank]

    async def list_all_jobs(self):
        return [100]


@pytest.fixture
def settings():
    return EthernetSettings.model_validate({
        'dev-prefix': 'nat',
        'network-layer': 'L3',
        'int-network': '10.251.0.0/16',
        'ext-network': '10.250.0.0/16',
        'mtu': 1500,
        'domain-name': 'dom.example',
        'reverse-nat': {'vm-port': 22,
                        'min-host-port': 60222,
                        'max-host-port': 60322},
    })


@pytest.fixture
def batch():
    # VMs 0,1 on this node (rank 0, master), VMs 2,3 on node1
    return FakeBatch([0, 0, 1, 1])


@pytest.fixture
def cluster(context, tmp_path, batch):
    (tmp_path / 'resources.yaml').write_text(
        'default:\n  networks:\n    - eth_l3\n  default: true\n')
    (tmp_path / 'templates.yaml').write_text(
        'mytpl:\n  resource-set: default\n')
    context.rsets.load(str(tmp_path / 'resources.yaml'))
    context.tpls.load(str(tmp_path / 'templates.yaml'), 'user')
    return Cluster(context.tpls, 'mytpl:4', batchmgr=batch)


@pytest.fixture
def worker(settings, batch, fake_runner, tmp_path):
    plan = NetworkPlan.from_settings('eth_l3', settings)
    tracker = Tracker(str(tmp_path / 'tracker.db'), fake_runner)

    counters = collections.defaultdict(int)

    def alloc_name(prefix):
        name = f'{prefix}{counters[prefix]}'
        counters[prefix] += 1
        return name

    # Port ids as reported by the fake ovs-ofctl show
    listings = {
        'nat_ibr0': ' 1(nat_veth0)\n 2(nat_veth1)\n'
                    ' 3(nat_tap0)\n 4(nat_tap1)\n 5(nat_ibr0_0)\n',
        'nat_xbr': ' 7(nat_veth0b)\n',
    }
    fake_runner.respond_with(
        ['ovs-ofctl', 'show'],
        lambda argv: (0, listings[argv[-1]], ''))

    return EthNetworkWorker(plan, settings, batch, fake_runner, tracker,
                            host_names=lambda r: f'node{r}',
                            alloc_name=alloc_name,
                            resolver=lambda host: f'10.0.0.{host[-1]}')


async def test_init_and_cleanup_node(worker, fake_runner):
    await worker.init_node()

    assert ['ovs-vsctl', '--may-exist', 'add-br', 'nat_xbr'] \
        in fake_runner.calls
    assert ['ovs-vsctl', 'set', 'bridge', 'nat_xbr',
            'other-config:hwaddr=52:54:00:ff:ff:ff'] in fake_runner.calls
    assert ['ip', 'addr', 'add', '10.250.255.254/16', 'dev', 'nat_xbr'] \
        in fake_runner.calls
    # The external gateway flow program was installed
    assert ['ovs-ofctl', 'add-flow', '-OOpenFlow13', 'nat_xbr',
            'priority=1000,dl_type=0x0806,actions=goto_table=50'] \
        in fake_runner.calls
    # Outbound NAT
    assert any(c[:5] == ['nft', 'add', 'rule', 'ip', 'pcocc']
               and 'masquerade' in c for c in fake_runner.calls)

    await worker.cleanup_node()
    assert ['ovs-vsctl', '--if-exist', 'del-br', 'nat_xbr'] \
        in fake_runner.calls


async def test_alloc_node_resources(worker, cluster, batch, fake_runner):
    await worker.alloc_node_resources(cluster)
    calls = fake_runner.calls

    # Internal bridge and taps for the two local VMs
    assert ['ovs-vsctl', '--may-exist', 'add-br', 'nat_ibr0'] in calls
    assert ['ip', 'tuntap', 'add', 'nat_tap0', 'mode', 'tap'] in calls
    assert ['ip', 'tuntap', 'add', 'nat_tap1', 'mode', 'tap'] in calls

    # One VXLAN tunnel towards node1, keyed with the allocated id
    assert ['ovs-vsctl', 'add-port', 'nat_ibr0', 'nat_ibr0_0', '--',
            'set', 'interface', 'nat_ibr0_0', 'type=vxlan',
            'options:remote_ip=10.0.0.1', 'options:key=1024'] in calls

    # Master-node netns with the host interface in the VM network
    assert ['ip', 'netns', 'add', 'nat_ns_eth_l3_100'] in calls
    assert ['ip', 'link', 'set', 'nat_veth1b',
            'address', '52:54:00:ff:ff:fd'] in calls
    assert ['ip', 'netns', 'exec', 'nat_ns_eth_l3_100', 'ip', 'addr',
            'add', '10.251.255.253/16', 'dev', 'nat_veth1b'] in calls

    # Flood groups: locals+host for the host iface, others for each VM
    assert ['ovs-ofctl', 'mod-group', '-OOpenFlow13', 'nat_ibr0',
            'group_id=1,type=all,bucket=output:3,bucket=output:4,'
            'bucket=output:2'] in calls
    assert ['ovs-ofctl', 'mod-group', '-OOpenFlow13', 'nat_ibr0',
            'group_id=100,type=all,bucket=output:4,bucket=output:2,'
            'bucket=output:5'] in calls
    assert ['ovs-ofctl', 'mod-group', '-OOpenFlow13', 'nat_ibr0',
            'group_id=101,type=all,bucket=output:3,bucket=output:2,'
            'bucket=output:5'] in calls
    assert ['ovs-ofctl', 'mod-group', '-OOpenFlow13', 'nat_ibr0',
            'group_id=2,type=all,bucket=output:3,bucket=output:4,'
            'bucket=output:5'] in calls

    # dnsmasq launched in the netns
    dnsmasq = [c for c in calls if '/usr/sbin/dnsmasq' in c]
    assert len(dnsmasq) == 1
    assert dnsmasq[0][:4] == ['ip', 'netns', 'exec', 'nat_ns_eth_l3_100']
    assert '--domain=dom.example.' in dnsmasq[0]

    # Reverse NAT for both local VMs, in both NAT chains
    dnat = [c for c in calls if 'dnat' in c]
    assert len(dnat) == 4
    assert ['nft', 'add', 'rule', 'ip', 'pcocc', 'prerouting',
            'tcp', 'dport', '60222', 'dnat', 'to', '10.250.0.1:22',
            'comment', '"pcocc-rnat-100-vm0-prerouting"'] in calls

    # Flows were pushed in one batch per bridge
    assert sum(1 for c in calls
               if c[:2] == ['ovs-ofctl', 'add-flows']) == 2

    # Published state: rnat ports and the resource record
    kv = batch.kvstore
    assert (await kv.get('/pcocc/cluster/100/rnat/0/22')).value == '60222'
    assert (await kv.get('/pcocc/cluster/100/rnat/1/22')).value == '60223'

    net_res = yaml.safe_load(
        (await kv.get('/pcocc/cluster/100/eth_l3/0')).value)
    assert net_res['global'] == {'int_br_name': 'nat_ibr0',
                                 'key_id': 1024,
                                 'ext_ips': [0, 1, 2, 3, 4],
                                 'master': 0}
    assert net_res['vm-0'] == {'tap_name': 'nat_tap0',
                               'hwaddr': '52:54:00:00:00:00',
                               'port_id': 3,
                               'domain-name': 'dom.example',
                               'host_port': 60222}


async def test_load_free_and_teardown(worker, cluster, batch,
                                      fake_runner):
    await worker.alloc_node_resources(cluster)

    await worker.load_node_resources(cluster)
    assert cluster.vms[0].eth_ifs['eth_l3'] == {
        'tap': 'nat_tap0', 'hwaddr': '52:54:00:00:00:00',
        'host_port': '60222'}
    assert 'eth_l3' not in cluster.vms[2].eth_ifs  # remote VM

    # Freeing returns the tunnel key and external IPs to the pool
    await worker.free_node_resources(cluster)
    assert await worker.key_ida.alloc_one() == 0
    assert await worker.natip_ida.alloc(1) == [0]

    # Tracker teardown removes everything that was created
    fake_runner.respond(['nft', '-j', '-a', 'list'],
                        stdout='{"nftables": []}')
    await worker.tracker.cleanup_ref('100')

    assert ['ip', 'link', 'del', 'nat_tap0'] in fake_runner.calls
    assert ['ip', 'link', 'del', 'nat_tap1'] in fake_runner.calls
    assert ['ip', 'link', 'del', 'nat_veth0'] in fake_runner.calls
    assert ['ip', 'netns', 'delete', 'nat_ns_eth_l3_100'] \
        in fake_runner.calls
    assert ['ovs-ofctl', 'del-flows', '-OOpenFlow13', 'nat_xbr',
            'cookie=100/-1'] in fake_runner.calls
    assert ['ovs-vsctl', '--if-exist', 'del-br', 'nat_ibr0'] \
        in fake_runner.calls
    assert worker.tracker.list_objs() == []


async def test_no_local_vms_is_a_noop(worker, cluster, batch,
                                      fake_runner):
    batch.node_rank = 5  # not hosting any VM of this network
    await worker.alloc_node_resources(cluster)
    assert fake_runner.calls == []
