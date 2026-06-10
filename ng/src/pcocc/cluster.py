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
"""Virtual cluster model.

A Cluster is a list of VMs instantiated from template definitions like
``"mytpl:3,other:1"``; each VM rank maps onto a batch task rank.
"""
from typing import Optional

from .batch.base import BatchManager
from .config.templates import DriveImageType, Template, TemplateConfig
from .errors import PcoccError

# Serial ports exposed to each guest through virtio-serial
QEMU_GUEST_AGENT_PORT = 'org.qemu.guest_agent.0'
VM_SERIAL_PORTS = ['taskcontrolport', 'taskioport', 'taskinputport',
                   'pcocc_agent', QEMU_GUEST_AGENT_PORT]


class InvalidClusterError(PcoccError):
    """Raised when the cluster definition cannot be parsed."""

    def __init__(self, error: str):
        super().__init__('Unable to parse cluster definition: ' + error)


class InvalidVMError(PcoccError):
    """Raised when referencing an invalid VM."""

    def __init__(self, index: object, error: str):
        super().__init__(f'Unable to reference vm{index}: {error}')


class VM:
    def __init__(self, rank: int, template: Template,
                 batchmgr: Optional[BatchManager] = None):
        self.rank = rank
        self.template = template
        self.batchmgr = batchmgr

        # Network resources attached during node setup
        self.eth_ifs: dict[str, dict] = {}
        self.vfio_ifs: dict[str, dict] = {}
        self.mounts: dict[str, dict] = {}

    @property
    def name(self) -> str:
        return f'vm{self.rank}'

    @property
    def networks(self) -> 'list[str]':
        return self.template.rset.networks

    @property
    def serial_ports(self) -> 'list[str]':
        return list(VM_SERIAL_PORTS)

    @property
    def image_type(self) -> DriveImageType:
        return self.template.image_type()

    def resolve_image(self) -> 'tuple[Optional[str], int]':
        return self.template.resolve_image()

    @property
    def wait_for_poweroff(self) -> bool:
        return bool(self.template.persistent_drives)

    def _require_batch(self) -> BatchManager:
        if self.batchmgr is None:
            raise PcoccError(f'vm{self.rank} is not attached to a job')
        return self.batchmgr

    def is_on_node(self) -> bool:
        return self._require_batch().is_rank_local(self.rank)

    def get_host_rank(self) -> int:
        return self._require_batch().get_host_rank(self.rank)

    @property
    def rank_on_host(self) -> int:
        return self._require_batch().get_rank_on_host(self.rank)

    def add_eth_if(self, net_name: str, tap: str, hwaddr: str,
                   host_port: str = '') -> None:
        self.eth_ifs[net_name] = {'tap': tap, 'hwaddr': hwaddr}
        if host_port:
            self.eth_ifs[net_name]['host_port'] = host_port

    def add_vfio_if(self, net_name: str, vf_name: str) -> None:
        self.vfio_ifs[net_name] = {'vf_name': vf_name}


class VMList(list):
    def __getitem__(self, item):
        try:
            return list.__getitem__(self, item)
        except IndexError as err:
            raise InvalidVMError(item, str(err)) from None


class Cluster:
    def __init__(self, tpls: TemplateConfig, template_string: str,
                 batchmgr: Optional[BatchManager] = None,
                 resource_only: bool = False):
        self.vms = VMList()
        self.definition = template_string
        self.batchmgr = batchmgr

        resource_definitions = []
        count = 0
        try:
            for tpl_def in template_string.split(','):
                tpl_def = tpl_def.strip()

                if ':' in tpl_def:
                    # Handle the 'repo:vm:count' case as well
                    spl = tpl_def.split(':')
                    tpl_name = ':'.join(spl[:-1])
                    tpl_count = int(spl[-1])
                else:
                    tpl_name, tpl_count = tpl_def, 1

                if resource_only:
                    tpl_name = tpls.resource_template(tpl_name)

                template = tpls[tpl_name]
                for i in range(tpl_count):
                    self.vms.append(VM(count + i, template, batchmgr))

                count += tpl_count
                resource_definitions.append(
                    f'{template.rset.name}:{tpl_count}')
        except (KeyError, ValueError):
            raise InvalidClusterError(repr(self.definition)) from None

        self.resource_definition = ','.join(resource_definitions)

    def vm_count(self) -> int:
        return len(self.vms)
