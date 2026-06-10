import json

import pytest

from pcocc.errors import PcoccError
from pcocc.net import firewall
from pcocc.net.netlink import TAP, NetDev, NetNameSpace, VEth, find_free_dev_name
from pcocc.net.ovs import OVSBridge, OVSCookie, format_flow
from pcocc.util.proc import FakeRunner


@pytest.fixture
def runner():
    return FakeRunner()


async def test_netdev_commands(runner):
    dev = NetDev(runner, 'nat-xbr0')

    await dev.set_mtu(1500)
    await dev.set_hwaddr('52:54:00:00:00:01')
    await dev.add_ip('10.250.0.1', 16)
    await dev.add_route('10.251.0.0/16', gateway='10.250.0.1')
    await dev.enable()
    await dev.delete()

    assert runner.calls == [
        ['ip', 'link', 'set', 'nat-xbr0', 'mtu', '1500'],
        ['ip', 'link', 'set', 'nat-xbr0', 'address', '52:54:00:00:00:01'],
        ['ip', 'addr', 'add', '10.250.0.1/16', 'dev', 'nat-xbr0'],
        ['ip', 'route', 'add', '10.251.0.0/16', 'via', '10.250.0.1',
         'dev', 'nat-xbr0'],
        ['ip', 'link', 'set', 'nat-xbr0', 'up'],
        ['ip', 'link', 'del', 'nat-xbr0'],
    ]


async def test_netns_prefix(runner):
    dev = NetDev(runner, 'veth0', netns='natns')
    await dev.enable()
    assert runner.calls == [
        ['ip', 'netns', 'exec', 'natns',
         'ip', 'link', 'set', 'veth0', 'up']]


async def test_add_ip_idemp(runner):
    runner.respond(['ip', 'addr', 'add'], returncode=2,
                   stderr='RTNETLINK answers: File exists\n')

    dev = NetDev(runner, 'br0')
    await dev.add_ip_idemp('10.0.0.1', 16)  # no exception


async def test_veth_and_tap(runner):
    veth = VEth(runner, 'natveth0')
    await veth.create()
    assert veth.peer().name == 'natveth0b'
    assert ['ip', 'link', 'add', 'natveth0', 'type', 'veth',
            'peer', 'name', 'natveth0b'] in runner.calls

    tap = TAP(runner, 'nattap0')
    await tap.create()
    await tap.connect('br0')
    assert ['ip', 'tuntap', 'add', 'nattap0', 'mode', 'tap'] \
        in runner.calls
    assert ['ip', 'link', 'set', 'nattap0', 'master', 'br0'] \
        in runner.calls


async def test_netns(runner):
    ns = NetNameSpace(runner, 'natns')
    await ns.create()
    await ns.delete()
    assert runner.calls == [['ip', 'netns', 'add', 'natns'],
                            ['ip', 'netns', 'delete', 'natns']]


def test_find_free_dev_name():
    lister = lambda: ['nattap0', 'nattap1', 'nattap3', 'other0']  # noqa: E731
    assert find_free_dev_name('nattap', lister) == 'nattap2'
    assert find_free_dev_name('pv', lister) == 'pv0'


def test_format_flow():
    assert format_flow('arp', 'resub(,50)', table=0, priority=1000) == \
        'priority=1000,arp,actions=resub(,50)'
    assert format_flow('ip', 'drop', table=20, priority=0,
                       cookie='0x42') == \
        'table=20,priority=0,cookie=0x42,ip,actions=drop'
    assert format_flow(None, None, table=None, priority=None) == ''


async def test_ovs_bridge(runner):
    runner.respond(['ovs-ofctl', 'show'],
                   stdout=' 1(natveth0): addr...\n 2(vxlan1): addr...\n')

    bridge = OVSBridge(runner, 'natxbr0')
    await bridge.create()
    assert runner.calls[0] == ['ovs-vsctl', '--may-exist', 'add-br',
                               'natxbr0']
    assert runner.calls[1] == ['ovs-ofctl', 'del-flows', '-OOpenFlow13',
                               'natxbr0', '--strict', 'priority=0']

    assert await bridge.add_port('natveth0') == 1
    assert ['ovs-vsctl', '--may-exist', 'add-port', 'natxbr0',
            'natveth0'] in runner.calls

    port = await bridge.add_tunnel('vxlan1', 'vxlan', '10.0.0.2', 42)
    assert port == 2
    assert ['ovs-vsctl', 'add-port', 'natxbr0', 'vxlan1', '--', 'set',
            'interface', 'vxlan1', 'type=vxlan',
            'options:remote_ip=10.0.0.2', 'options:key=42'] \
        in runner.calls

    with pytest.raises(PcoccError, match='not found'):
        await bridge.get_port_id('missing')

    await bridge.add_flow('in_port=1', 'output:2', table=30)
    assert runner.calls[-1] == [
        'ovs-ofctl', 'add-flow', '-OOpenFlow13', 'natxbr0',
        'table=30,priority=1000,in_port=1,actions=output:2']

    await bridge.create_group(1)
    await bridge.set_group_members(1, [2, 3])
    assert runner.calls[-1] == [
        'ovs-ofctl', 'mod-group', '-OOpenFlow13', 'natxbr0',
        'group_id=1,type=all,bucket=output:2,bucket=output:3']

    await bridge.delete()
    assert runner.calls[-1] == ['ovs-vsctl', '--if-exist', 'del-br',
                                'natxbr0']


async def test_ovs_deferred_flows(runner):
    bridge = OVSBridge(runner, 'br0')
    bridge.defer()
    await bridge.add_flow('arp', 'resub(,50)')
    await bridge.add_flow('ip', 'resub(,20)')
    assert runner.calls == []

    await bridge.push_flows()
    assert runner.calls[-1][:4] == ['ovs-ofctl', 'add-flows',
                                    '-OOpenFlow13', 'br0']


async def test_ovs_cookie(runner):
    cookie = OVSCookie(runner, '0x64', 'br0')
    await cookie.create()
    await cookie.delete()
    assert runner.calls == [
        ['ovs-ofctl', 'del-flows', '-OOpenFlow13', 'br0',
         'cookie=0x64/-1']]


async def test_nft_table_setup(runner):
    await firewall.setup_nat_table(runner)

    assert ['nft', 'add', 'table', 'ip', 'pcocc'] in runner.calls
    assert ['nft', 'add', 'chain', 'ip', 'pcocc', 'prerouting',
            '{ type nat hook prerouting priority -100 ; }'] \
        in runner.calls
    assert ['nft', 'add', 'chain', 'ip', 'pcocc', 'output',
            '{ type nat hook output priority -100 ; }'] in runner.calls


async def test_nft_reverse_nat_rule(runner):
    rule = firewall.reverse_nat_rule(runner, 60222, '10.250.0.2', 22,
                                     'pcocc-rnat-job1-vm0', 'prerouting')
    await rule.create()

    assert runner.calls == [
        ['nft', 'add', 'rule', 'ip', 'pcocc', 'prerouting',
         'tcp', 'dport', '60222', 'dnat', 'to', '10.250.0.2:22',
         'comment', '"pcocc-rnat-job1-vm0"']]

    # Deletion resolves the rule handle from its comment
    listing = {'nftables': [
        {'metainfo': {}},
        {'rule': {'family': 'ip', 'table': 'pcocc',
                  'chain': 'prerouting', 'handle': 7,
                  'comment': 'pcocc-rnat-job1-vm0'}},
        {'rule': {'family': 'ip', 'table': 'pcocc',
                  'chain': 'prerouting', 'handle': 8,
                  'comment': 'other'}},
    ]}
    runner.respond(['nft', '-j', '-a', 'list'],
                   stdout=json.dumps(listing))

    await rule.delete()
    assert runner.calls[-1] == ['nft', 'delete', 'rule', 'ip', 'pcocc',
                                'prerouting', 'handle', '7']


async def test_nft_delete_missing_rule(runner):
    runner.respond(['nft', '-j', '-a', 'list'],
                   stdout='{"nftables": []}')

    rule = firewall.NftRule(runner, 'prerouting', 'tcp dport 1 drop',
                            'gone')
    await rule.delete()
    # No delete command issued
    assert not any(c[:2] == ['nft', 'delete'] for c in runner.calls)


async def test_masquerade(runner):
    await firewall.setup_masquerade_chain(runner)
    rule = firewall.masquerade_rule(runner, '10.250.0.0/16',
                                    'pcocc-masq-nat')
    await rule.create()

    assert runner.calls[-1] == [
        'nft', 'add', 'rule', 'ip', 'pcocc', 'postrouting',
        'ip', 'saddr', '10.250.0.0/16', 'masquerade',
        'comment', '"pcocc-masq-nat"']
