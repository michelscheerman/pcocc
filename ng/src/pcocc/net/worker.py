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
"""Node-level Ethernet network setup and teardown.

Applies the pure flow programs from :mod:`pcocc.net.ethernet` on a
compute node when a virtual cluster is allocated: per-cluster internal
bridge, taps for local VMs, VXLAN tunnels towards remote hosts,
broadcast groups, the master-node network namespace with its DHCP/DNS
daemon, NAT gateway flows and reverse-NAT port mappings. Everything
created is registered with the tracker for rollback at job teardown.
"""
import os
import tempfile
from typing import Callable, Optional

import yaml

from ..batch.base import BatchManager
from ..cluster import VM, Cluster
from ..config.models import EthernetSettings
from ..errors import PcoccError
from ..util.proc import CommandRunner
from . import ethernet, firewall
from .addressing import resolve_host
from .ethernet import MIN_TUNNEL_KEY, NetworkPlan
from .idallocator import IDAllocator
from .netlink import TAP, NetNameSpace, VEth, find_free_dev_name
from .ovs import OVSBridge, OVSCookie
from .tracker import NetPort, NetworkSetupError, PidDaemon, Tracker, find_free_port

# Allocates a free device name for a prefix
NameAllocator = Callable[[str], str]
# Resolves a host rank to its hostname
HostNames = Callable[[int], str]
# Resolves a hostname to an IP address
HostResolver = Callable[[str], str]

KEY_ALLOC_PATH = 'net/type/ethernet/key_alloc_state'
NATIP_ALLOC_PATH = 'net/type/ethernet/natip_alloc_state'


class EthNetworkWorker:
    def __init__(self, plan: NetworkPlan, settings: EthernetSettings,
                 batchmgr: BatchManager, runner: CommandRunner,
                 tracker: Tracker,
                 host_names: HostNames,
                 alloc_name: Optional[NameAllocator] = None,
                 resolver: HostResolver = resolve_host):
        self.plan = plan
        self.settings = settings
        self.batchmgr = batchmgr
        self.runner = runner
        self.tracker = tracker
        self.host_names = host_names
        self.alloc_name = alloc_name or find_free_dev_name
        self.resolver = resolver

        self.key_ida = IDAllocator(batchmgr, KEY_ALLOC_PATH,
                                   ethernet.MAX_TUNNEL_KEY
                                   - MIN_TUNNEL_KEY + 1)
        self.natip_ida = IDAllocator(
            batchmgr, NATIP_ALLOC_PATH,
            2 ** (32 - plan.ext_network_bits) - 2)

    @property
    def _ref(self) -> str:
        return str(self.batchmgr.batchid)

    @property
    def _is_l3(self) -> bool:
        return self.plan.network_layer == 'L3'

    def _net_vms(self, cluster: Cluster) -> list[VM]:
        return [vm for vm in cluster.vms
                if self.plan.name in vm.networks]

    def _resource_key(self) -> str:
        return f'{self.plan.name}/{self.batchmgr.node_rank}'

    # -- node lifecycle -----------------------------------------------------

    async def init_node(self) -> None:
        """Sets up the shared external bridge and NAT (L3 networks)."""
        if not self._is_l3:
            return

        ext_br = OVSBridge(self.runner, self.plan.ext_br_name)
        await ext_br.create()
        await ext_br.set_hwaddr(self.plan.ext_br_hwaddr)
        await ext_br.enable()
        await ext_br.add_ip_idemp(self.plan.ext_gw_ip,
                                  self.plan.ext_network_bits)

        for flow in ethernet.ext_bridge_init_flows(self.plan):
            await ext_br.add_flow(*self._flow_args(flow))

        # Outbound NAT for the VM external range
        await firewall.setup_nat_table(self.runner)
        await firewall.setup_masquerade_chain(self.runner)
        ext_net = f'{self.plan.ext_network}/{self.plan.ext_network_bits}'
        await firewall.masquerade_rule(
            self.runner, ext_net,
            f'pcocc-masq-{self.plan.name}').create()

    async def cleanup_node(self) -> None:
        if self._is_l3:
            await OVSBridge(self.runner, self.plan.ext_br_name).delete()
            await firewall.teardown_nat_table(self.runner)

    # -- cluster resources ----------------------------------------------------

    async def alloc_node_resources(self, cluster: Cluster) -> None:
        hosts = set()
        net_ranks = []
        for vm in self._net_vms(cluster):
            hosts.add(vm.get_host_rank())
            net_ranks.append(vm.rank)

        # No VM on this node: nothing to do
        if self.batchmgr.node_rank not in hosts:
            return

        attrs = self.plan.vm_attrs(net_ranks)
        master = min(hosts)
        net_res: dict[str, dict] = {}

        key_id = MIN_TUNNEL_KEY + await self.key_ida.coll_alloc_one(
            master, f'{self.plan.name}_tun_key')

        # Per-cluster internal bridge
        int_br = OVSBridge(self.runner,
                           self.alloc_name(self.plan.int_br_prefix))
        await self.tracker.create_with_ref(self._ref, int_br)
        await int_br.set_mtu(self.plan.mtu)
        await int_br.enable()

        ext_br: Optional[OVSBridge] = None
        ext_cookie: Optional[OVSCookie] = None
        int_veth_port = -1
        ext_ips: list[int] = []
        if self._is_l3:
            # Allocate external IPs and connect to the external bridge
            ext_ips = await self.natip_ida.coll_alloc(
                len(attrs), master, f'{self.plan.name}_extip_key')
            for vm_attr in attrs.values():
                vm_attr['ext_ip'] = ethernet.vm_ext_ip(
                    self.plan, ext_ips[vm_attr['net_rank']])

            ext_br = OVSBridge(self.runner, self.plan.ext_br_name)
            cookie = OVSCookie(self.runner, self._ref,
                               self.plan.ext_br_name)
            await self.tracker.create_with_ref(self._ref, cookie)
            ext_cookie = cookie

            int_veth = VEth(self.runner,
                            self.alloc_name(self.plan.veth_prefix))
            await self.tracker.create_with_ref(self._ref, int_veth)
            ext_veth = int_veth.peer()

            int_veth_port = await int_br.add_port(int_veth.name)
            await ext_br.add_port(ext_veth.name)
            for veth in (int_veth, ext_veth):
                await veth.enable()
                await veth.set_mtu(self.plan.mtu)

        # Master node hosts an interface in the VM network in a netns
        netns_name = self.plan.netns_name(self.batchmgr.batchid)
        br_veth_port = -1
        if self.batchmgr.node_rank == master:
            await self.tracker.create_with_ref(
                self._ref, NetNameSpace(self.runner, netns_name))

            br_veth = VEth(self.runner,
                           self.alloc_name(self.plan.veth_prefix))
            await self.tracker.create_with_ref(self._ref, br_veth)
            host_veth = br_veth.peer()

            await br_veth.enable()
            br_veth_port = await int_br.add_port(br_veth.name)

            await host_veth.set_hwaddr(self.plan.int_host_hwaddr)
            await host_veth.set_netns(netns_name)
            await host_veth.enable()

            if self._is_l3:
                await host_veth.add_ip(self.plan.int_host_ip,
                                       self.plan.int_network_bits)
                await host_veth.add_route('default',
                                          self.plan.int_gw_ip)

        # Program the flows in one batch at the end
        int_br.defer()
        if ext_br is not None:
            ext_br.defer()

        for flow in ethernet.int_bridge_classifier_flows(self.plan):
            await int_br.add_flow(*self._flow_args(flow))

        if self._is_l3:
            assert ext_br is not None and ext_cookie is not None
            # ARP responders for VM/host addresses on both bridges
            for vm_attr in attrs.values():
                await int_br.add_flow(*self._flow_args(
                    ethernet.arp_responder_flow(vm_attr['mac_addr'],
                                                vm_attr['int_ip'])))
                await ext_br.add_flow(*self._flow_args(
                    ethernet.arp_responder_flow(self.plan.int_br_hwaddr,
                                                vm_attr['ext_ip'])),
                    cookie=ext_cookie.value)
            # ARP responder for the virtual gateway
            await int_br.add_flow(*self._flow_args(
                ethernet.arp_responder_flow(self.plan.int_br_hwaddr,
                                            self.plan.int_gw_ip)))

        # L2 forwarding
        local_ports: list[int] = []
        remote_ports: list[int] = []
        host_tunnels: dict[int, int] = {}
        local_vms: list[VM] = []

        await int_br.create_group(1)

        for vm in self._net_vms(cluster):
            if vm.is_on_node():
                tap = TAP(self.runner,
                          self.alloc_name(self.plan.tap_prefix))
                await self.tracker.create_with_ref(self._ref, tap)
                await tap.enable()
                await tap.set_mtu(self.plan.mtu)
                port_id = await int_br.add_port(tap.name)

                local_ports.append(port_id)
                local_vms.append(vm)
                await int_br.create_group(vm.rank + 100)

                for flow in ethernet.vm_l2_flows(
                        attrs[vm.rank]['mac_addr'], port_id,
                        vm.rank + 100):
                    await int_br.add_flow(*self._flow_args(flow))

                net_res[f'vm-{vm.rank}'] = {
                    'tap_name': tap.name,
                    'hwaddr': attrs[vm.rank]['mac_addr'],
                    'port_id': port_id}
                if self._is_l3 and self.settings.domain_name:
                    net_res[f'vm-{vm.rank}']['domain-name'] = \
                        self.settings.domain_name
            else:
                # Tunnel to the remote host carrying this VM, if needed
                host_rank = vm.get_host_rank()
                if host_rank not in host_tunnels:
                    hostname = (self.host_names(host_rank)
                                + self.settings.host_if_suffix)
                    tunnel_port = await int_br.add_tunnel(
                        f'{int_br.name}_{len(host_tunnels)}', 'vxlan',
                        self.resolver(hostname), key_id)
                    host_tunnels[host_rank] = tunnel_port
                    remote_ports.append(tunnel_port)

                    for flow in ethernet.tunnel_l2_flows(tunnel_port):
                        await int_br.add_flow(*self._flow_args(flow))

                    # Deliver packets for the host interface in the VM
                    # network towards the master node
                    if host_rank == master:
                        await int_br.add_flow(*self._flow_args(
                            ethernet.l2_unicast_flow(
                                self.plan.int_host_hwaddr, tunnel_port)))

                await int_br.add_flow(*self._flow_args(
                    ethernet.l2_unicast_flow(attrs[vm.rank]['mac_addr'],
                                             host_tunnels[host_rank])))

        # Host interface on the virtual network (master node)
        if self.batchmgr.node_rank == master:
            local_ports.append(br_veth_port)
            await int_br.create_group(2)

            for flow in ethernet.vm_l2_flows(self.plan.int_host_hwaddr,
                                             br_veth_port, 2):
                await int_br.add_flow(*self._flow_args(flow))

        # Flood port groups: everyone except the sender
        await int_br.set_group_members(1, local_ports)
        for i, vm in enumerate(local_vms):
            await int_br.set_group_members(
                vm.rank + 100,
                local_ports[:i] + local_ports[i + 1:] + remote_ports)
        if self.batchmgr.node_rank == master:
            await int_br.set_group_members(
                2, local_ports[:-1] + remote_ports)

        if self._is_l3:
            assert ext_br is not None and ext_cookie is not None
            # Deliver gateway-bound packets to the external bridge
            await int_br.add_flow(*self._flow_args(
                ethernet.l2_unicast_flow(self.plan.ext_br_hwaddr,
                                         int_veth_port)))

            # NAT routing program + per-VM rewrite/forwarding entries
            for flow in ethernet.gateway_l3_static_flows(self.plan):
                await int_br.add_flow(*self._flow_args(flow))

            for vm_attr in attrs.values():
                for flow in ethernet.vm_rewrite_flows(
                        vm_attr['int_ip'], vm_attr['ext_ip']):
                    await int_br.add_flow(*self._flow_args(flow))
                await int_br.add_flow(*self._flow_args(
                    ethernet.vm_forwarding_flow(vm_attr['int_ip'],
                                                vm_attr['mac_addr'])))
                await ext_br.add_flow(*self._flow_args(
                    ethernet.ext_forwarding_flow(vm_attr['ext_ip'],
                                                 int_veth_port)),
                    cookie=ext_cookie.value)

            if self.batchmgr.node_rank == master:
                await self._setup_dnsmasq(attrs, netns_name)

            if self.settings.reverse_nat:
                await self._setup_reverse_nat(local_vms, attrs, net_res)

        await int_br.push_flows()
        if ext_br is not None:
            await ext_br.push_flows()

        net_res['global'] = {'int_br_name': int_br.name,
                             'key_id': key_id,
                             'ext_ips': ext_ips,
                             'master': master}
        await self.batchmgr.write_key('cluster', self._resource_key(),
                                      yaml.dump(net_res))

    async def free_node_resources(self, cluster: Cluster) -> None:
        """Releases the cluster-wide ids held by this network."""
        if not any(vm.is_on_node() for vm in self._net_vms(cluster)):
            return

        net_res = await self._load_resources()
        if net_res['global']['master'] != self.batchmgr.node_rank:
            return

        try:
            await self.key_ida.free_one(
                int(net_res['global']['key_id']) - MIN_TUNNEL_KEY)
            await self.natip_ida.free(net_res['global']['ext_ips'])
        except PcoccError as err:
            raise NetworkSetupError(
                f'{self.plan.name}: {err}') from None

    async def load_node_resources(self, cluster: Cluster) -> None:
        """Attaches the allocated interfaces to the local VM objects."""
        net_res = None
        for vm in self._net_vms(cluster):
            if not vm.is_on_node():
                continue
            if net_res is None:
                net_res = await self._load_resources()

            vm_res = net_res[f'vm-{vm.rank}']
            vm.add_eth_if(self.plan.name, vm_res['tap_name'],
                          vm_res['hwaddr'],
                          str(vm_res.get('host_port', '')))

    async def _load_resources(self) -> dict:
        data = await self.batchmgr.read_key('cluster',
                                            self._resource_key())
        if not data:
            raise NetworkSetupError(
                'unable to load resources for network ' + self.plan.name)
        return yaml.safe_load(data)

    # -- helpers ---------------------------------------------------------------

    @staticmethod
    def _flow_args(flow: ethernet.Flow) -> 'tuple[Optional[str], str, int, int]':
        match, action, table, priority = flow
        return match, action, table, priority

    async def _setup_dnsmasq(self, attrs: dict[int, dict],
                             netns_name: str) -> None:
        domain = self.settings.domain_name

        fd, dhcp_file = tempfile.mkstemp()
        with os.fdopen(fd, 'w') as f:
            f.write('\n'.join(
                ethernet.dhcp_host_entries(self.plan, attrs, domain))
                + '\n')
        fd, dns_file = tempfile.mkstemp()
        with os.fdopen(fd, 'w') as f:
            f.write('\n'.join(
                ethernet.dns_host_entries(self.plan, attrs, domain))
                + '\n')
        os.chmod(dhcp_file, 0o644)
        os.chmod(dns_file, 0o644)

        pid_file = f'/var/run/pcocc_dnsmasq_{netns_name}.pid'
        await self.tracker.create_with_ref(
            self._ref, PidDaemon(self.runner, pid_file))

        argv = ethernet.build_dnsmasq_argv(
            self.plan, netns_name, pid_file, dhcp_file, dns_file,
            domain_name=domain,
            dns_server=self.settings.dns_server,
            ntp_server=self.settings.ntp_server)
        await self.runner.run(['ip', 'netns', 'exec', netns_name, *argv])

    async def _setup_reverse_nat(self, local_vms: list[VM],
                                 attrs: dict[int, dict],
                                 net_res: dict[str, dict]) -> None:
        rnat = self.settings.reverse_nat
        assert rnat is not None
        if rnat.min_host_port is None or rnat.max_host_port is None:
            raise NetworkSetupError(
                'reverse NAT requires a host port range')

        for vm in local_vms:
            host_port = find_free_port(self.tracker, rnat.min_host_port,
                                       rnat.max_host_port)
            await self.tracker.create_with_ref(
                self._ref, NetPort(self.runner, host_port))

            for chain in ('prerouting', 'output'):
                rule = firewall.reverse_nat_rule(
                    self.runner, host_port, attrs[vm.rank]['ext_ip'],
                    rnat.vm_port,
                    f'pcocc-rnat-{self._ref}-vm{vm.rank}-{chain}', chain)
                await self.tracker.create_with_ref(self._ref, rule)

            net_res[f'vm-{vm.rank}']['host_port'] = host_port
            await self.batchmgr.write_key(
                'cluster', f'rnat/{vm.rank}/{rnat.vm_port}',
                str(host_port))
