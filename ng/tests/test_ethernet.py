"""Tests for the Ethernet network building blocks.

The expected flow strings are pinned against the command transcript of
the legacy implementation (see the legacy tests/test_ethnetwork.py).
"""
import pytest

from pcocc.config.models import EthernetSettings
from pcocc.net.addressing import get_ip_on_network, mac_gen_hwaddr, make_mask, num_to_dotted_quad
from pcocc.net.ethernet import (
    NetworkPlan,
    arp_responder_flow,
    build_dnsmasq_argv,
    dhcp_host_entries,
    dns_host_entries,
    ext_bridge_init_flows,
    l2_broadcast_flow,
    l2_unicast_flow,
)
from pcocc.net.ovs import format_flow


@pytest.fixture
def plan():
    settings = EthernetSettings.model_validate({
        'dev-prefix': 'nat',
        'network-layer': 'L3',
        'int-network': '10.251.0.0/16',
        'ext-network': '10.250.0.0/16',
        'mtu': 1500,
    })
    return NetworkPlan.from_settings('eth_l3', settings)


def test_addressing_helpers():
    assert mac_gen_hwaddr('52:54:00', 0) == '52:54:00:00:00:00'
    assert mac_gen_hwaddr('52:54:00', 16) == '52:54:00:00:00:10'
    assert mac_gen_hwaddr('52:54:00', -1) == '52:54:00:ff:ff:ff'
    assert mac_gen_hwaddr('52:54:00', -3) == '52:54:00:ff:ff:fd'

    with pytest.raises(ValueError):
        mac_gen_hwaddr('52:54:00', 16 ** 6)

    assert get_ip_on_network('10.250.0.0', 1) == '10.250.0.1'
    assert get_ip_on_network('10.250.0.0', 2 ** 16 - 2) == '10.250.255.254'
    assert num_to_dotted_quad(make_mask(16)) == '255.255.0.0'


def test_network_plan(plan):
    # Values matching the legacy transcript for this configuration
    assert plan.ext_br_name == 'nat_xbr'
    assert plan.int_br_prefix == 'nat_ibr'
    assert plan.tap_prefix == 'nat_tap'
    assert plan.netns_name(100) == 'nat_ns_eth_l3_100'

    assert plan.ext_br_hwaddr == '52:54:00:ff:ff:ff'
    assert plan.int_br_hwaddr == '52:54:00:ff:ff:fe'
    assert plan.int_host_hwaddr == '52:54:00:ff:ff:fd'

    assert plan.ext_gw_ip == '10.250.255.254'
    assert plan.int_gw_ip == '10.251.255.254'
    assert plan.int_host_ip == '10.251.255.253'
    assert plan.int_netmask == '255.255.0.0'

    assert plan.vm_hwaddr(0) == '52:54:00:00:00:00'
    assert plan.vm_int_ip(0) == '10.251.0.1'


def test_ext_bridge_init_flows_golden(plan):
    # Rendered exactly as in the legacy ovs-ofctl transcript
    rendered = [format_flow(match, action, table, priority)
                for match, action, table, priority
                in ext_bridge_init_flows(plan)]

    assert rendered == [
        'priority=1000,dl_type=0x0806,actions=goto_table=50',
        'priority=1000,dl_src=52:54:00:ff:ff:ff,actions=goto_table=20',
        'priority=0,actions=goto_table=30',
        'table=30,priority=1000,dl_dst=52:54:00:ff:ff:ff,'
        'actions=output:LOCAL',
        'table=50,priority=1000,dl_type=0x0806, nw_dst=10.250.255.254,'
        'actions=move:NXM_OF_ETH_SRC[]->NXM_OF_ETH_DST[], '
        'mod_dl_src:52:54:00:ff:ff:ff, load:0x2->NXM_OF_ARP_OP[], '
        'move:NXM_NX_ARP_SHA[]->NXM_NX_ARP_THA[], '
        'move:NXM_OF_ARP_SPA[]->NXM_OF_ARP_TPA[], '
        'load:0x525400ffffff->NXM_NX_ARP_SHA[], '
        'load:0xafafffe->NXM_OF_ARP_SPA[], in_port',
    ]


def test_arp_responder_uses_compact_hex():
    _match, action, table, _priority = arp_responder_flow(
        '52:54:00:00:00:01', '10.251.0.2')
    assert 'load:0x525400000001->NXM_NX_ARP_SHA[]' in action
    assert 'load:0xafb0002->NXM_OF_ARP_SPA[]' in action
    assert table == 50


def test_l2_flows():
    assert format_flow(*l2_unicast_flow('52:54:00:00:00:01', 3)) == \
        'table=30,priority=1000,dl_dst=52:54:00:00:00:01,actions=output:3'
    assert format_flow(*l2_broadcast_flow(1)) == \
        'table=30,priority=100,dl_dst=ff:ff:ff:ff:ff:ff,actions=group:1'


def test_vm_attrs(plan):
    attrs = plan.vm_attrs([0, 1, 5])

    assert attrs[0] == {'net_rank': 0,
                        'mac_addr': '52:54:00:00:00:00',
                        'int_ip': '10.251.0.1'}
    assert attrs[5] == {'net_rank': 2,
                        'mac_addr': '52:54:00:00:00:02',
                        'int_ip': '10.251.0.3'}
    # Host interface record
    assert attrs[-1] == {'net_rank': 3,
                         'mac_addr': '52:54:00:ff:ff:fd',
                         'int_ip': '10.251.255.253'}


def test_dnsmasq_argv_golden(plan):
    argv = build_dnsmasq_argv(
        plan, 'nat_ns_eth_l3_100',
        pid_file='/var/run/pcocc_dnsmasq_nat_ns_eth_l3_100.pid',
        dhcp_hosts_file='/tmp/dhcp_hosts',
        hosts_file='/tmp/hosts',
        domain_name='pcocc.example.com')

    # Matches the legacy invocation transcript
    assert argv == [
        '/usr/sbin/dnsmasq',
        '--dhcp-authoritative',
        '--pid-file=/var/run/pcocc_dnsmasq_nat_ns_eth_l3_100.pid',
        '--conf-file=',
        '--leasefile-ro',
        '--dhcp-lease-max=65536',
        '--dhcp-hostsfile', '/tmp/dhcp_hosts',
        '--domain=pcocc.example.com.',
        '--dhcp-option=15,pcocc.example.com.',
        '--dhcp-option=119,pcocc.example.com',
        '--dhcp-option=26,1450',
        '--dhcp-option=option:dns-server,10.251.255.253',
        '--dhcp-option=option:netmask,255.255.0.0',
        '--dhcp-option=option:router,10.251.255.254',
        '-F', '10.251.0.0,static',
        '-h', '-E', '-H', '/tmp/hosts',
    ]


def test_dhcp_and_dns_entries(plan):
    attrs = plan.vm_attrs([0, 1])

    # Legacy dnsmasq file formats
    assert dhcp_host_entries(plan, attrs, 'dom.example') == [
        '52:54:00:00:00:00,10.251.0.1,vm0.dom.example,infinite',
        '52:54:00:00:00:01,10.251.0.2,vm1.dom.example,infinite',
    ]
    assert dns_host_entries(plan, attrs, 'dom.example') == [
        '10.251.0.1 vm0.dom.example',
        '10.251.0.2 vm1.dom.example',
    ]
    assert dns_host_entries(plan, attrs) == [
        '10.251.0.1 vm0',
        '10.251.0.2 vm1',
    ]

def test_int_bridge_classifier_golden(plan):
    from pcocc.net.ethernet import int_bridge_classifier_flows

    rendered = [format_flow(*flow)
                for flow in int_bridge_classifier_flows(plan)]
    assert rendered == [
        'priority=1000,dl_type=0x0806,arp_op=0x1,actions=goto_table=50',
        'priority=1000,dl_dst=52:54:00:ff:ff:fe,actions=goto_table=20',
        'priority=0,actions=goto_table=30',
        'table=50,priority=0,actions=resubmit(,30)',
    ]


def test_vm_and_tunnel_l2_flows():
    from pcocc.net.ethernet import tunnel_l2_flows, vm_l2_flows

    rendered = [format_flow(*flow)
                for flow in vm_l2_flows('52:54:00:00:00:00', 3, 100)]
    assert rendered == [
        'table=30,priority=1000,dl_dst=52:54:00:00:00:00,actions=output:3',
        'table=30,priority=1000,in_port=3,'
        'dl_dst=01:00:00:00:00:00/01:00:00:00:00:00,actions=group=100',
        'table=30,priority=100,in_port=3,actions=group=100',
    ]

    rendered = [format_flow(*flow) for flow in tunnel_l2_flows(7)]
    assert rendered == [
        'table=30,priority=1000,in_port=7,'
        'dl_dst=01:00:00:00:00:00/01:00:00:00:00:00,actions=group=1',
        'table=30,priority=100,in_port=7,actions=group=1',
    ]


def test_gateway_l3_static_flows_golden(plan):
    from pcocc.net.ethernet import gateway_l3_static_flows

    rendered = [format_flow(*flow)
                for flow in gateway_l3_static_flows(plan)]
    assert rendered == [
        'table=20,priority=2000,dl_type=0x0800, '
        'nw_dst=10.250.0.0/16,nw_src=10.250.255.254,'
        'actions=mod_nw_src=10.251.255.254, goto_table=22',
        'table=20,priority=2000,dl_type=0x0800, '
        'nw_src=10.251.0.0/16,nw_dst=10.251.255.254,'
        'actions=mod_nw_dst=10.250.255.254, goto_table=23',
        'table=20,priority=1000,dl_type=0x0800, '
        'nw_dst=10.251.0.0/16, nw_src=10.251.0.0/16,'
        'actions=goto_table=30',
        'table=20,priority=1000,dl_type=0x0800, nw_dst=10.250.0.0/16, ,'
        'actions=goto_table=22',
        'table=20,priority=1000,dl_type=0x0800, nw_src=10.251.0.0/16,'
        'actions=goto_table=23',
        'table=20,priority=0,actions=drop',
        'table=22,priority=1000,dl_type=0x0800,nw_dst=10.250.255.254,'
        'actions=goto_table=23',
        'table=25,priority=1000,dl_type=0x0800,,'
        'actions=mod_dl_src:52:54:00:ff:ff:fe,goto_table=27',
        'table=27,priority=0,dl_type=0x0800,,'
        'actions=mod_dl_dst:52:54:00:ff:ff:ff,goto_table=30',
    ]


def test_vm_nat_flows(plan):
    from pcocc.net.ethernet import (
        ext_forwarding_flow,
        vm_ext_ip,
        vm_forwarding_flow,
        vm_rewrite_flows,
    )

    assert vm_ext_ip(plan, 0) == '10.250.0.1'

    rendered = [format_flow(*flow)
                for flow in vm_rewrite_flows('10.251.0.1', '10.250.0.1')]
    assert rendered == [
        'table=22,priority=1000,dl_type=0x0800,nw_dst=10.250.0.1,'
        'actions=mod_nw_dst:10.251.0.1,goto_table=25',
        'table=23,priority=1000,dl_type=0x0800,nw_src=10.251.0.1,'
        'actions=mod_nw_src:10.250.0.1,goto_table=25',
    ]

    assert format_flow(*vm_forwarding_flow('10.251.0.1',
                                           '52:54:00:00:00:00')) == \
        'table=27,priority=1000,dl_type=0x0800,nw_dst=10.251.0.1,' \
        'actions=mod_dl_dst:52:54:00:00:00:00,goto_table=30'

    assert format_flow(*ext_forwarding_flow('10.250.0.1', 4)) == \
        'table=20,priority=1000,dl_type=0x0800,nw_dst=10.250.0.1,' \
        'actions=output:4'
