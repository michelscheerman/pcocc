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
"""Pure Qemu command-line builder.

Takes a fully-resolved :class:`VMSpec` (all host probing — KVM/vhost
availability, NUMA topology, prepared disk snapshots and cloud-init
seeds — is done by the caller) and returns the qemu argv. The flag
spelling and ordering reproduce the legacy ``Hypervisor.py`` exactly so
that behavior can be golden-tested and compared across versions.
"""
from dataclasses import dataclass, field
from typing import Optional

from ..errors import PcoccError


class HypervisorError(PcoccError):
    def __init__(self, error: str):
        super().__init__('Failed to launch VM: ' + error)


@dataclass
class DriveSpec:
    path: str
    name: str            # qemu block id, e.g. 'drive0'
    cache: str = 'unsafe'


@dataclass
class TapNetSpec:
    net_name: str
    tap_name: str
    hwaddr: str
    model: str = 'virtio-net'


@dataclass
class VfioNetSpec:
    vf_name: str


@dataclass
class MountSpec:
    name: str            # 9p mount tag and fsdev id
    host_path: str
    readonly: bool = False


@dataclass
class SerialPortSpec:
    name: str            # virtio-serial port name seen by the guest
    socket_path: str


@dataclass
class VMSpec:
    """Everything needed to build the qemu command line for one VM."""
    qemu_bin: str = 'qemu-system-x86_64'
    machine_type: str = 'pc'
    kvm: bool = True
    vhost: bool = True
    qemu_version: float = 2.1

    # vCPUs (excluding emulator cores) and their NUMA placement.
    # cores_on_numa maps a host NUMA node to the physical cores backing
    # the vCPUs; autobind activates explicit qemu NUMA nodes and memory
    # binding when the physical resources match the VM definition.
    num_cores: int = 1
    total_mem_mb: int = 1024
    cores_on_numa: dict[int, list[int]] = field(default_factory=lambda: {0: [0]})
    autobind: bool = False

    drives: list[DriveSpec] = field(default_factory=list)
    disk_model: str = 'virtio'
    tap_nets: list[TapNetSpec] = field(default_factory=list)
    vfio_nets: list[VfioNetSpec] = field(default_factory=list)
    mounts: list[MountSpec] = field(default_factory=list)
    serial_ports: list[SerialPortSpec] = field(default_factory=list)

    qmp_socket_path: str = ''
    console_socket_path: str = ''

    remote_display: Optional[str] = None  # None or 'spice'
    spice_args: list[str] = field(default_factory=list)
    cloud_seed_iso: Optional[str] = None
    incoming_mem_file: Optional[str] = None
    custom_args: list[str] = field(default_factory=list)


def block_args(model: str, path: str, name: str, index: int,
               cache: str) -> list[str]:
    if model == 'virtio':
        return _vblk_args(path, name, index, cache)
    if model == 'ide':
        return _ide_args(path, name, index, cache)
    if model == 'virtio-scsi':
        return _scsi_args(path, name, index, cache)

    raise HypervisorError(f'Unknown block device model: {model}')


def _drive_args(path: str, name: str, cache: str) -> list[str]:
    return ['-drive',
            f'file={path},cache={cache},id={name},discard=on,if=none']


def _iothread_args(name: str) -> list[str]:
    return ['-object', f'iothread,id=ioth-{name}']


def _vblk_args(path: str, name: str, index: int, cache: str) -> list[str]:
    cmd = _iothread_args(name)

    # Keep the addressing scheme used in previous versions for
    # compatibility
    if index == 0:
        dev_addr = 6
        func = 0
    else:
        dev_addr = (index - 1) // 3 + 7
        func = (index - 1) % 3

    cmd += ['-device',
            f'virtio-blk-pci,id=vblk-{name},multifunction=on,'
            f'drive={name},addr={dev_addr:02d}.{func}']

    return cmd + _drive_args(path, name, cache)


def _ide_args(path: str, name: str, index: int, cache: str) -> list[str]:
    cmd = []
    if index == 0:
        cmd += ['-device', 'ich9-ahci,id=ahci,addr=06.0']

    cmd += ['-device', f'ide-hd,drive={name},bus=ahci.{index}']

    return cmd + _drive_args(path, name, cache)


def _scsi_args(path: str, name: str, index: int, cache: str) -> list[str]:
    cmd = _iothread_args(name)
    cmd += ['-device',
            f'scsi-hd,id=scsi-hd-{name},bus=scsi0.0,scsi-id={index},'
            f'drive={name}']

    return cmd + _drive_args(path, name, cache)


def build_qemu_args(spec: VMSpec) -> list[str]:
    """Builds the complete qemu argv for a VM."""
    cmdline = [spec.qemu_bin]

    if spec.incoming_mem_file:
        cmdline += ['-incoming', f'exec: lzop -dc {spec.incoming_mem_file}']

    # Basic machine definition
    if spec.kvm:
        cmdline += ['-machine', f'type={spec.machine_type},accel=kvm']
        cmdline += ['-cpu', 'host']
    else:
        cmdline += ['-machine', f'type={spec.machine_type}']

    cmdline += ['-S']
    cmdline += ['-rtc', 'base=utc']
    cmdline += ['-device', 'qxl-vga,id=video0,ram_size=67108864,'
                'vram_size=67108864,vgamem_mb=16']

    # SCSI controller for the cdrom and optionally for disk drives
    cmdline += ['-device', 'virtio-scsi-pci,id=scsi0']

    for index, drive in enumerate(spec.drives):
        cmdline += block_args(spec.disk_model, drive.path, drive.name,
                              index, drive.cache)

    if '-boot' not in spec.custom_args:
        cmdline += ['-boot', 'order=cd']

    # Memory: reserve 15% of the allocation for qemu overhead and round
    # to a multiple of the NUMA node count
    total_mem = int(spec.total_mem_mb * 0.85)
    total_mem = total_mem - (total_mem % len(spec.cores_on_numa))
    cmdline += ['-m', str(total_mem)]

    # CPU topology
    if spec.qemu_version > 2:
        cmdline += ['-smp', f'threads=1,cores=1,sockets={spec.num_cores}']
    else:
        cmdline += ['-smp',
                    f'{spec.num_cores},sockets={len(spec.cores_on_numa)}']

    if spec.autobind:
        start_cpu = 0
        for i, numa_node in enumerate(sorted(spec.cores_on_numa)):
            ncores_on_node = len(spec.cores_on_numa[numa_node])
            last_cpu = start_cpu + ncores_on_node - 1
            if spec.qemu_version > 2:
                mem_per_node = total_mem // len(spec.cores_on_numa)
                cmdline += ['-numa',
                            f'node,memdev=ram-{i},'
                            f'cpus={start_cpu}-{last_cpu},nodeid={i}']
                cmdline += ['-object',
                            f'memory-backend-ram,size={mem_per_node}M,'
                            'policy=preferred,prealloc=yes,'
                            f'host-nodes={numa_node},id=ram-{i}']
            else:
                cmdline += ['-numa',
                            f'node,cpus={start_cpu}-{start_cpu + ncores_on_node - 1},nodeid={i}']

            start_cpu += ncores_on_node
    else:
        # Legacy compat: the original code re-emitted -m in this branch
        cmdline += ['-m', str(total_mem)]

    # Ethernet interfaces
    vhost_string = ',vhost=on' if spec.vhost else ''
    for net in spec.tap_nets:
        cmdline += ['-netdev',
                    f'tap,ifname={net.tap_name},script=no,downscript=no,id=tap_{net.net_name}{vhost_string}'
                    ,
                    '-device',
                    f'{net.model},netdev=tap_{net.net_name},id={net.net_name},mac={net.hwaddr}']

    # VFIO interfaces
    for vfio in spec.vfio_nets:
        cmdline += ['-device', f'vfio-pci,host={vfio.vf_name}']

    # Mount points (virtio-9p)
    for mount in spec.mounts:
        readonly_string = ',readonly' if mount.readonly else ''
        cmdline += ['-fsdev',
                    f'local,id={mount.name},path={mount.host_path},security_model=none{readonly_string}']
        cmdline += ['-device',
                    f'virtio-9p-pci,fsdev={mount.name},mount_tag={mount.name}']

    # Monitor
    cmdline += ['-qmp', f'unix:{spec.qmp_socket_path},server,nowait']

    # Serial console
    cmdline += ['-chardev',
                f'socket,id=charserial0,path={spec.console_socket_path},server,nowait',
                '-device', 'isa-serial,chardev=charserial0,id=serial0']

    # Custom serial ports
    if spec.serial_ports:
        cmdline += ['-device',
                    f'virtio-serial,id=ser0,max_ports={len(spec.serial_ports) + 2}']
        for i, serial in enumerate(spec.serial_ports):
            serialid = i + 1
            cmdline += ['-chardev',
                        f'socket,id=charserial{serialid},path={serial.socket_path},server,nowait'
                        ]
            cmdline += ['-device',
                        f'virtserialport,chardev=charserial{serialid},'
                        f'id=ioserial{serialid},name={serial.name}']

    # Virtio RNG
    cmdline += ['-object', 'rng-random,filename=/dev/urandom,id=rng0']
    cmdline += ['-device', 'virtio-rng-pci,rng=rng0']

    # Display
    if spec.remote_display == 'spice':
        cmdline += spec.spice_args
    elif not spec.remote_display:
        cmdline += ['-display', 'none']
    else:
        raise HypervisorError('Unsupported remote display type: '
                              + str(spec.remote_display))

    # cloud-init seed
    if spec.cloud_seed_iso:
        cmdline += ['-drive',
                    f'id=cdrom0,if=none,format=raw,readonly=on,file={spec.cloud_seed_iso}'
                    ]
        cmdline += ['-device', 'scsi-cd,bus=scsi0.0,drive=cdrom0']

    if spec.custom_args:
        cmdline += spec.custom_args

    return cmdline
