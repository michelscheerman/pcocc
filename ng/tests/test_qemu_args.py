"""Golden tests for the qemu command line builder.

The expected argv are derived from the legacy Hypervisor.py code paths:
any change to these lists is a change to how VMs are launched and must
be reviewed accordingly.
"""
import pytest

from pcocc.hypervisor.qemu_args import (
    DriveSpec,
    HypervisorError,
    MountSpec,
    SerialPortSpec,
    TapNetSpec,
    VfioNetSpec,
    VMSpec,
    build_qemu_args,
)


def full_spec():
    return VMSpec(
        qemu_bin='qemu-system-x86_64',
        machine_type='pc',
        kvm=True,
        vhost=True,
        qemu_version=2.1,
        num_cores=4,
        total_mem_mb=4096,
        cores_on_numa={0: [0, 1], 1: [2, 3]},
        autobind=True,
        drives=[DriveSpec('/tmp/snapshot', 'drive0', 'unsafe'),
                DriveSpec('/data/drive1', 'drive1', 'writeback')],
        disk_model='virtio',
        tap_nets=[TapNetSpec('nat', 'nat-tap0', '52:54:00:00:00:01')],
        vfio_nets=[VfioNetSpec('0000:81:00.1')],
        mounts=[MountSpec('homedir', '/home', readonly=False)],
        serial_ports=[
            SerialPortSpec('taskcontrolport', '/run/serial_tc'),
            SerialPortSpec('pcocc_agent', '/run/serial_agent')],
        qmp_socket_path='/run/monitor_socket',
        console_socket_path='/run/console_socket',
        cloud_seed_iso='/run/cloud_seed',
        custom_args=['-cdrom', '/iso/my.iso'],
    )


def test_full_vm_golden():
    # 4096 * 0.85 = 3481, rounded down to a multiple of 2 NUMA nodes
    assert build_qemu_args(full_spec()) == [
        'qemu-system-x86_64',
        '-machine', 'type=pc,accel=kvm',
        '-cpu', 'host',
        '-S',
        '-rtc', 'base=utc',
        '-device', 'qxl-vga,id=video0,ram_size=67108864,'
                   'vram_size=67108864,vgamem_mb=16',
        '-device', 'virtio-scsi-pci,id=scsi0',
        # drive0: virtio-blk at the legacy compat address 06.0
        '-object', 'iothread,id=ioth-drive0',
        '-device', 'virtio-blk-pci,id=vblk-drive0,multifunction=on,'
                   'drive=drive0,addr=06.0',
        '-drive', 'file=/tmp/snapshot,cache=unsafe,id=drive0,'
                  'discard=on,if=none',
        # drive1: next slot 07.0
        '-object', 'iothread,id=ioth-drive1',
        '-device', 'virtio-blk-pci,id=vblk-drive1,multifunction=on,'
                   'drive=drive1,addr=07.0',
        '-drive', 'file=/data/drive1,cache=writeback,id=drive1,'
                  'discard=on,if=none',
        '-boot', 'order=cd',
        '-m', '3480',
        '-smp', 'threads=1,cores=1,sockets=4',
        '-numa', 'node,memdev=ram-0,cpus=0-1,nodeid=0',
        '-object', 'memory-backend-ram,size=1740M,policy=preferred,'
                   'prealloc=yes,host-nodes=0,id=ram-0',
        '-numa', 'node,memdev=ram-1,cpus=2-3,nodeid=1',
        '-object', 'memory-backend-ram,size=1740M,policy=preferred,'
                   'prealloc=yes,host-nodes=1,id=ram-1',
        '-netdev', 'tap,ifname=nat-tap0,script=no,downscript=no,'
                   'id=tap_nat,vhost=on',
        '-device', 'virtio-net,netdev=tap_nat,id=nat,'
                   'mac=52:54:00:00:00:01',
        '-device', 'vfio-pci,host=0000:81:00.1',
        '-fsdev', 'local,id=homedir,path=/home,security_model=none',
        '-device', 'virtio-9p-pci,fsdev=homedir,mount_tag=homedir',
        '-qmp', 'unix:/run/monitor_socket,server,nowait',
        '-chardev', 'socket,id=charserial0,path=/run/console_socket,'
                    'server,nowait',
        '-device', 'isa-serial,chardev=charserial0,id=serial0',
        '-device', 'virtio-serial,id=ser0,max_ports=4',
        '-chardev', 'socket,id=charserial1,path=/run/serial_tc,'
                    'server,nowait',
        '-device', 'virtserialport,chardev=charserial1,id=ioserial1,'
                   'name=taskcontrolport',
        '-chardev', 'socket,id=charserial2,path=/run/serial_agent,'
                    'server,nowait',
        '-device', 'virtserialport,chardev=charserial2,id=ioserial2,'
                   'name=pcocc_agent',
        '-object', 'rng-random,filename=/dev/urandom,id=rng0',
        '-device', 'virtio-rng-pci,rng=rng0',
        '-display', 'none',
        '-drive', 'id=cdrom0,if=none,format=raw,readonly=on,'
                  'file=/run/cloud_seed',
        '-device', 'scsi-cd,bus=scsi0.0,drive=cdrom0',
        '-cdrom', '/iso/my.iso',
    ]


def test_minimal_vm_golden():
    spec = VMSpec(kvm=False, vhost=False, num_cores=1, total_mem_mb=1024,
                  cores_on_numa={0: [0]}, autobind=False,
                  qmp_socket_path='/run/mon', console_socket_path='/run/con')

    assert build_qemu_args(spec) == [
        'qemu-system-x86_64',
        '-machine', 'type=pc',
        '-S',
        '-rtc', 'base=utc',
        '-device', 'qxl-vga,id=video0,ram_size=67108864,'
                   'vram_size=67108864,vgamem_mb=16',
        '-device', 'virtio-scsi-pci,id=scsi0',
        '-boot', 'order=cd',
        '-m', '870',
        '-smp', 'threads=1,cores=1,sockets=1',
        # Legacy compat: -m re-emitted when autobind is off
        '-m', '870',
        '-qmp', 'unix:/run/mon,server,nowait',
        '-chardev', 'socket,id=charserial0,path=/run/con,server,nowait',
        '-device', 'isa-serial,chardev=charserial0,id=serial0',
        '-object', 'rng-random,filename=/dev/urandom,id=rng0',
        '-device', 'virtio-rng-pci,rng=rng0',
        '-display', 'none',
    ]


def test_restore_adds_incoming_first():
    spec = VMSpec(incoming_mem_file='/ckpt/memory-vm0')
    args = build_qemu_args(spec)
    assert args[1:3] == ['-incoming', 'exec: lzop -dc /ckpt/memory-vm0']


def test_ide_drives():
    spec = VMSpec(disk_model='ide',
                  drives=[DriveSpec('/img0', 'drive0', 'unsafe'),
                          DriveSpec('/img1', 'drive1', 'unsafe')])
    args = build_qemu_args(spec)

    # The AHCI controller is added once, before the first disk
    assert args.count('ich9-ahci,id=ahci,addr=06.0') == 1
    idx = args.index('ich9-ahci,id=ahci,addr=06.0')
    assert args[idx + 2] == 'ide-hd,drive=drive0,bus=ahci.0'
    assert 'ide-hd,drive=drive1,bus=ahci.1' in args


def test_scsi_drives():
    spec = VMSpec(disk_model='virtio-scsi',
                  drives=[DriveSpec('/img0', 'drive0', 'unsafe')])
    args = build_qemu_args(spec)
    assert 'scsi-hd,id=scsi-hd-drive0,bus=scsi0.0,scsi-id=0,' \
           'drive=drive0' in args


def test_virtio_blk_addressing():
    # drive0 at 06.0, then three functions per slot starting at 07
    spec = VMSpec(drives=[DriveSpec(f'/img{i}', f'drive{i}', 'unsafe')
                          for i in range(5)])
    args = ' '.join(build_qemu_args(spec))
    assert 'vblk-drive0,multifunction=on,drive=drive0,addr=06.0' in args
    assert 'vblk-drive1,multifunction=on,drive=drive1,addr=07.0' in args
    assert 'vblk-drive2,multifunction=on,drive=drive2,addr=07.1' in args
    assert 'vblk-drive3,multifunction=on,drive=drive3,addr=07.2' in args
    assert 'vblk-drive4,multifunction=on,drive=drive4,addr=08.0' in args


def test_custom_boot_order_not_overridden():
    spec = VMSpec(custom_args=['-boot', 'order=n'])
    args = build_qemu_args(spec)
    assert args.count('-boot') == 1
    assert 'order=n' in args


def test_readonly_mount():
    spec = VMSpec(mounts=[MountSpec('data', '/srv/data', readonly=True)])
    args = build_qemu_args(spec)
    assert 'local,id=data,path=/srv/data,security_model=none,readonly' \
        in args


def test_old_qemu_smp_and_numa():
    spec = VMSpec(qemu_version=1.6, num_cores=4, total_mem_mb=2048,
                  cores_on_numa={0: [0, 1], 1: [2, 3]}, autobind=True)
    args = build_qemu_args(spec)
    assert '4,sockets=2' in args
    assert 'node,cpus=0-1,nodeid=0' in args
    assert 'node,cpus=2-3,nodeid=1' in args
    assert not any('memory-backend-ram' in a for a in args)


def test_spice_display():
    spec = VMSpec(remote_display='spice',
                  spice_args=['-spice', 'port=5900', '-vga', 'qxl'])
    args = build_qemu_args(spec)
    assert '-spice' in args
    assert '-display' not in args


def test_unknown_display_rejected():
    with pytest.raises(HypervisorError, match='remote display'):
        build_qemu_args(VMSpec(remote_display='vnc'))


def test_unknown_disk_model_rejected():
    spec = VMSpec(disk_model='floppy',
                  drives=[DriveSpec('/img', 'drive0', 'unsafe')])
    with pytest.raises(HypervisorError, match='block device model'):
        build_qemu_args(spec)
