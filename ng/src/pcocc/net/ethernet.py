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
"""Private Ethernet networks over Open vSwitch.

This module holds the *pure* parts of the network setup as testable
building blocks: address plans, OpenFlow rule programs (golden-tested
against the legacy implementation) and dnsmasq invocations. The
orchestration applying them on a node belongs to the network manager
(later milestone) which combines them with the device layer.
"""
from dataclasses import dataclass
from typing import Optional

from ..config.models import EthernetSettings
from .addressing import dotted_quad_to_num, get_ip_on_network, mac_gen_hwaddr, num_to_dotted_quad

# OpenFlow table layout (carried over from the legacy implementation)
CLASSIFIER_TABLE = 0
L3_FORWARD_TABLE = 20
L2_FORWARD_TABLE = 30
ARP_TABLE = 50

# VXLAN tunnel keys shared cluster-wide through the IDAllocator
MIN_TUNNEL_KEY = 1024
MAX_TUNNEL_KEY = 2 ** 16 - 1

# A flow is (match, action, table, priority) ready for OVSBridge.add_flow
Flow = tuple[Optional[str], str, int, int]


@dataclass
class NetworkPlan:
    """Address plan of one Ethernet network, derived from its settings."""
    name: str
    dev_prefix: str
    mtu: int
    network_layer: str
    int_network: str
    int_network_bits: int
    ext_network: str
    ext_network_bits: int
    mac_prefix: str

    @classmethod
    def from_settings(cls, name: str,
                      settings: EthernetSettings) -> 'NetworkPlan':
        int_net, int_bits = settings.int_network.split('/')
        ext_net, ext_bits = settings.ext_network.split('/')
        return cls(name=name,
                   dev_prefix=settings.dev_prefix,
                   mtu=settings.mtu,
                   network_layer=settings.network_layer,
                   int_network=int_net,
                   int_network_bits=int(int_bits),
                   ext_network=ext_net,
                   ext_network_bits=int(ext_bits),
                   mac_prefix=settings.mac_prefix)

    # -- device naming ---------------------------------------------------

    @property
    def ext_br_name(self) -> str:
        return self.dev_prefix + '_xbr'

    @property
    def int_br_prefix(self) -> str:
        return self.dev_prefix + '_ibr'

    @property
    def tap_prefix(self) -> str:
        return self.dev_prefix + '_tap'

    @property
    def veth_prefix(self) -> str:
        return self.dev_prefix + '_veth'

    def netns_name(self, batchid: int) -> str:
        return f'{self.dev_prefix}_ns_{self.name}_{batchid}'

    # -- infrastructure addresses ------------------------------------------

    @property
    def ext_br_hwaddr(self) -> str:
        return mac_gen_hwaddr(self.mac_prefix, -1)

    @property
    def int_br_hwaddr(self) -> str:
        return mac_gen_hwaddr(self.mac_prefix, -2)

    @property
    def int_host_hwaddr(self) -> str:
        return mac_gen_hwaddr(self.mac_prefix, -3)

    @property
    def ext_gw_ip(self) -> str:
        return get_ip_on_network(self.ext_network,
                                 2 ** (32 - self.ext_network_bits) - 2)

    @property
    def int_gw_ip(self) -> str:
        return get_ip_on_network(self.int_network,
                                 2 ** (32 - self.int_network_bits) - 2)

    @property
    def int_host_ip(self) -> str:
        return get_ip_on_network(self.int_network,
                                 2 ** (32 - self.int_network_bits) - 3)

    @property
    def int_netmask(self) -> str:
        return num_to_dotted_quad(
            (2 ** self.int_network_bits - 1)
            << (32 - self.int_network_bits))

    # -- per-VM addresses ---------------------------------------------------

    def vm_hwaddr(self, net_rank: int) -> str:
        return mac_gen_hwaddr(self.mac_prefix, net_rank)

    def vm_int_ip(self, net_rank: int) -> str:
        return get_ip_on_network(self.int_network, net_rank + 1)

    def vm_attrs(self, net_ranks: 'list[int]') -> dict[int, dict]:
        """Computes per-VM network attributes, keyed by VM rank.

        The -1 entry describes the host interface in the VM network.
        """
        attrs = {}
        for net_rank, vm_rank in enumerate(net_ranks):
            attrs[vm_rank] = {'net_rank': net_rank,
                              'mac_addr': self.vm_hwaddr(net_rank),
                              'int_ip': self.vm_int_ip(net_rank)}

        attrs[-1] = {'net_rank': len(net_ranks),
                     'mac_addr': self.int_host_hwaddr,
                     'int_ip': self.int_host_ip}
        return attrs


def arp_responder_flow(mac_addr: str, ip: str) -> Flow:
    """ARP responder: answers who-has IP with the given MAC in-switch.

    String layout (including embedded spaces) is kept identical to the
    legacy implementation.
    """
    mac_hex = mac_addr.replace(':', '')
    ip_hex = f'{dotted_quad_to_num(ip):x}'

    match = f'dl_type=0x0806, nw_dst={ip}'
    action = ('move:NXM_OF_ETH_SRC[]->NXM_OF_ETH_DST[], '
              f'mod_dl_src:{mac_addr}, '
              'load:0x2->NXM_OF_ARP_OP[], '
              'move:NXM_NX_ARP_SHA[]->NXM_NX_ARP_THA[], '
              'move:NXM_OF_ARP_SPA[]->NXM_OF_ARP_TPA[], '
              f'load:0x{mac_hex}->NXM_NX_ARP_SHA[], '
              f'load:0x{ip_hex}->NXM_OF_ARP_SPA[], '
              'in_port')
    return (match, action, ARP_TABLE, 1000)


def ext_bridge_init_flows(plan: NetworkPlan) -> list[Flow]:
    """Flow program installed on the external bridge at node init (L3).

    Classifier: ARP to the responder table, gateway-emitted traffic to
    L3 forwarding, everything else to L2; the L2 table delivers frames
    for the gateway MAC to the host stack.
    """
    return [
        ('dl_type=0x0806', f'goto_table={ARP_TABLE}',
         CLASSIFIER_TABLE, 1000),
        (f'dl_src={plan.ext_br_hwaddr}', f'goto_table={L3_FORWARD_TABLE}',
         CLASSIFIER_TABLE, 1000),
        (None, f'goto_table={L2_FORWARD_TABLE}', CLASSIFIER_TABLE, 0),
        (f'dl_dst={plan.ext_br_hwaddr}', 'output:LOCAL',
         L2_FORWARD_TABLE, 1000),
        arp_responder_flow(plan.ext_br_hwaddr, plan.ext_gw_ip),
    ]


def int_bridge_classifier_flows(plan: NetworkPlan) -> list[Flow]:
    """Classifier program of a per-cluster internal bridge.

    ARP requests go to the responder table, packets for the virtual
    gateway to L3 forwarding, everything else to L2; unanswered ARP
    falls through to L2 flooding.
    """
    return [
        ('dl_type=0x0806,arp_op=0x1', f'goto_table={ARP_TABLE}',
         CLASSIFIER_TABLE, 1000),
        (f'dl_dst={plan.int_br_hwaddr}', f'goto_table={L3_FORWARD_TABLE}',
         CLASSIFIER_TABLE, 1000),
        (None, f'goto_table={L2_FORWARD_TABLE}', CLASSIFIER_TABLE, 0),
        (None, f'resubmit(,{L2_FORWARD_TABLE})', ARP_TABLE, 0),
    ]


BROADCAST_MATCH = 'dl_dst=01:00:00:00:00:00/01:00:00:00:00:00'


def vm_l2_flows(hwaddr: str, port_id: int, group_id: int) -> list[Flow]:
    """L2 program for one local VM port.

    Unicast towards the VM's MAC is delivered to its port; broadcasts
    and unknown unicast from the VM flood its group (everyone else).
    """
    return [
        (f'dl_dst={hwaddr}', f'output:{port_id}',
         L2_FORWARD_TABLE, 1000),
        (f'in_port={port_id},{BROADCAST_MATCH}', f'group={group_id}',
         L2_FORWARD_TABLE, 1000),
        (f'in_port={port_id}', f'group={group_id}',
         L2_FORWARD_TABLE, 100),
    ]


def tunnel_l2_flows(tunnel_port_id: int) -> list[Flow]:
    """Floods remote broadcasts/unknown unicast to the local ports."""
    return [
        (f'in_port={tunnel_port_id},{BROADCAST_MATCH}', 'group=1',
         L2_FORWARD_TABLE, 1000),
        (f'in_port={tunnel_port_id}', 'group=1',
         L2_FORWARD_TABLE, 100),
    ]


def gateway_l3_static_flows(plan: NetworkPlan) -> list[Flow]:
    """Static NAT routing program of the internal bridge (L3 mode).

    Traffic through the virtual gateway is rewritten between the
    internal (per-cluster) and external (host-visible) address spaces
    in dedicated rewrite tables, then re-routed at L2. Match/action
    strings are kept identical to the legacy implementation.
    """
    rewrite_dst = L3_FORWARD_TABLE + 2   # external dst -> internal dst
    rewrite_src = L3_FORWARD_TABLE + 3   # internal src -> external src
    route = L3_FORWARD_TABLE + 5
    forward = L3_FORWARD_TABLE + 7

    return [
        # Rewrite external gateway -> VM to internal gateway -> VM
        ('dl_type=0x0800, '
         f'nw_dst={plan.ext_network}/{plan.ext_network_bits},'
         f'nw_src={plan.ext_gw_ip}',
         f'mod_nw_src={plan.int_gw_ip}, goto_table={rewrite_dst}',
         L3_FORWARD_TABLE, 2000),
        # Rewrite VM -> internal gateway to VM -> external gateway
        ('dl_type=0x0800, '
         f'nw_src={plan.int_network}/{plan.int_network_bits},'
         f'nw_dst={plan.int_gw_ip}',
         f'mod_nw_dst={plan.ext_gw_ip}, goto_table={rewrite_src}',
         L3_FORWARD_TABLE, 2000),
        # Internal -> internal traffic goes straight to L2
        ('dl_type=0x0800, '
         f'nw_dst={plan.int_network}/{plan.int_network_bits}, '
         f'nw_src={plan.int_network}/{plan.int_network_bits}',
         f'goto_table={L2_FORWARD_TABLE}', L3_FORWARD_TABLE, 1000),
        # Packets entering the internal net targeting an external ip
        ('dl_type=0x0800, '
         f'nw_dst={plan.ext_network}/{plan.ext_network_bits}, ',
         f'goto_table={rewrite_dst}', L3_FORWARD_TABLE, 1000),
        # Packets leaving the internal net with an internal source ip
        ('dl_type=0x0800, '
         f'nw_src={plan.int_network}/{plan.int_network_bits}',
         f'goto_table={rewrite_src}', L3_FORWARD_TABLE, 1000),
        # Drop what cannot be routed
        (None, 'drop', L3_FORWARD_TABLE, 0),
        # VM -> external gateway must match the outbound rule even
        # though the destination is an external IP in the VM range
        (f'dl_type=0x0800,nw_dst={plan.ext_gw_ip}',
         f'goto_table={rewrite_src}', rewrite_dst, 1000),
        # Route from the internal gateway: set its MAC as source
        ('dl_type=0x0800,',
         f'mod_dl_src:{plan.int_br_hwaddr},goto_table={forward}',
         route, 1000),
        # Unknown IPs are external: forward towards the external bridge
        ('dl_type=0x0800,',
         f'mod_dl_dst:{plan.ext_br_hwaddr},goto_table={L2_FORWARD_TABLE}',
         forward, 0),
    ]


def vm_rewrite_flows(int_ip: str, ext_ip: str) -> list[Flow]:
    """NAT address rewriting between a VM's internal and external IP."""
    route = L3_FORWARD_TABLE + 5
    return [
        (f'dl_type=0x0800,nw_dst={ext_ip}',
         f'mod_nw_dst:{int_ip},goto_table={route}',
         L3_FORWARD_TABLE + 2, 1000),
        (f'dl_type=0x0800,nw_src={int_ip}',
         f'mod_nw_src:{ext_ip},goto_table={route}',
         L3_FORWARD_TABLE + 3, 1000),
    ]


def vm_forwarding_flow(int_ip: str, hwaddr: str) -> Flow:
    """Gateway-routed delivery: set the VM MAC and hand over to L2."""
    return (f'dl_type=0x0800,nw_dst={int_ip}',
            f'mod_dl_dst:{hwaddr},goto_table={L2_FORWARD_TABLE}',
            L3_FORWARD_TABLE + 7, 1000)


def ext_forwarding_flow(ext_ip: str, ext_port: int) -> Flow:
    """External bridge: steer a VM external IP to the cluster veth."""
    return (f'dl_type=0x0800,nw_dst={ext_ip}', f'output:{ext_port}',
            L3_FORWARD_TABLE, 1000)


def vm_ext_ip(plan: NetworkPlan, nat_id: int) -> str:
    """External IP corresponding to an allocated NAT id."""
    return get_ip_on_network(plan.ext_network, nat_id + 1)


def l2_unicast_flow(hwaddr: str, port_id: int) -> Flow:
    """Delivers frames for a known MAC to its switch port."""
    return (f'dl_dst={hwaddr}', f'output:{port_id}',
            L2_FORWARD_TABLE, 1000)


def l2_broadcast_flow(group_id: int) -> Flow:
    """Floods broadcast frames through an OpenFlow group."""
    return ('dl_dst=ff:ff:ff:ff:ff:ff', f'group:{group_id}',
            L2_FORWARD_TABLE, 100)


def build_dnsmasq_argv(plan: NetworkPlan, netns_name: str, pid_file: str,
                       dhcp_hosts_file: str, hosts_file: str,
                       domain_name: Optional[str] = None,
                       dns_server: Optional[str] = None,
                       ntp_server: Optional[str] = None) -> list[str]:
    """Builds the dnsmasq command serving DHCP/DNS for one network.

    The daemon runs inside the master node network namespace; static
    leases come from the generated hosts files.
    """
    argv = ['/usr/sbin/dnsmasq',
            '--dhcp-authoritative',
            f'--pid-file={pid_file}',
            '--conf-file=',
            '--leasefile-ro',
            '--dhcp-lease-max=65536',
            '--dhcp-hostsfile', dhcp_hosts_file]

    if domain_name:
        argv += [f'--domain={domain_name}.',
                 f'--dhcp-option=15,{domain_name}.',
                 f'--dhcp-option=119,{domain_name}']

    # Clamp the guest MTU below the tunnel overhead
    argv += [f'--dhcp-option=26,{plan.mtu - 50}']

    argv += [f'--dhcp-option=option:dns-server,{dns_server or plan.int_host_ip}']
    if ntp_server:
        argv += [f'--dhcp-option=option:ntp-server,{ntp_server}']

    argv += [f'--dhcp-option=option:netmask,{plan.int_netmask}',
             f'--dhcp-option=option:router,{plan.int_gw_ip}',
             '-F', f'{plan.int_network},static',
             '-h', '-E', '-H', hosts_file]

    return argv


def dhcp_host_entries(plan: NetworkPlan, vm_attrs: dict[int, dict],
                      domain_name: Optional[str] = None) -> list[str]:
    """Static DHCP host entries (legacy format: mac,ip,name,infinite)."""
    suffix = f'.{domain_name}' if domain_name else ''
    return [f'{attrs["mac_addr"]},{attrs["int_ip"]},vm{rank}{suffix},infinite'
            for rank, attrs in sorted(vm_attrs.items()) if rank >= 0]


def dns_host_entries(plan: NetworkPlan, vm_attrs: dict[int, dict],
                     domain_name: Optional[str] = None) -> list[str]:
    """hosts(5) entries resolving vmN names to their addresses."""
    suffix = f'.{domain_name}' if domain_name else ''
    return [f'{attrs["int_ip"]} vm{rank}{suffix}'
            for rank, attrs in sorted(vm_attrs.items()) if rank >= 0]
