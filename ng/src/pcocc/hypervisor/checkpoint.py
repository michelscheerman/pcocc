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
"""VM checkpoint, restore and disk save flows over QMP.

Memory is dumped through a qemu migration to an lzop-compressed file;
disks are saved with drive-backup. Restore boots qemu with
``-incoming exec: lzop -dc`` and resumes once the migration completes.
"""
import asyncio
import logging
import os
from collections.abc import AsyncIterator
from typing import Optional

from ..errors import PcoccError
from .qmp import VmQmp

DRIVE_SAVE_MODES = ('full', 'top')

POLL_INTERVAL_S = 1.0


class CheckpointError(PcoccError):
    def __init__(self, error: str):
        super().__init__('Failed to checkpoint/restore VM: ' + error)


def checkpoint_mem_file(rank: int, ckpt_dir: str) -> str:
    return os.path.join(ckpt_dir, f'memory-vm{rank}')


def checkpoint_img_file(rank: int, ckpt_dir: str) -> str:
    return os.path.join(ckpt_dir, f'disk-vm{rank}')


async def checkpoint_memory(qmp: VmQmp, dest_mem_file: str,
                            poll_interval: float = POLL_INTERVAL_S) -> None:
    """Dumps the VM memory to a compressed file and waits for completion.

    The VM is left stopped (the migration pauses it on convergence).
    """
    await qmp.set_migration_speed()
    await qmp.start_migration(dest_mem_file)

    while True:
        status = (await qmp.query_migration()).get('status')
        if status == 'completed':
            return
        if status in ('failed', 'cancelled'):
            raise CheckpointError(f'memory dump {status}')
        logging.debug('checkpoint: migration status %s', status)
        await asyncio.sleep(poll_interval)


async def save_drive(qmp: VmQmp, device: str, target: str,
                     sync: str = 'top',
                     freeze: Optional['GuestFreezer'] = None,
                     stop_vm: bool = False,
                     poll_interval: float = POLL_INTERVAL_S
                     ) -> AsyncIterator[tuple[int, int]]:
    """Backs up a drive to a file, yielding (offset, len) progress.

    Optionally freezes guest filesystems around the backup start and/or
    stops the VM for a fully consistent image.
    """
    if sync not in DRIVE_SAVE_MODES:
        raise CheckpointError(f'invalid drive save mode {sync}')

    frozen = False
    try:
        if freeze is not None:
            await freeze.freeze()
            frozen = True

        if stop_vm:
            await qmp.stop()

        await qmp.drive_backup(device, target, sync)

        while True:
            jobs = await qmp.query_block_jobs()
            job = next((j for j in jobs if j.get('device') == device), None)
            if job is None:
                return
            yield job.get('offset', 0), job.get('len', 0)
            await asyncio.sleep(poll_interval)
    finally:
        if frozen:
            assert freeze is not None
            await freeze.thaw()


async def wait_for_restore(qmp: VmQmp,
                           poll_interval: float = POLL_INTERVAL_S,
                           resume: bool = True) -> None:
    """Waits for an incoming migration to complete, then resumes the VM."""
    while True:
        status = await qmp.query_status()
        if status != 'inmigrate':
            break
        logging.debug('restore: waiting for incoming migration')
        await asyncio.sleep(poll_interval)

    if resume:
        await qmp.cont()


class GuestFreezer:
    """Interface for freezing/thawing guest filesystems (qemu-ga)."""

    async def freeze(self) -> None:
        raise NotImplementedError

    async def thaw(self) -> None:
        raise NotImplementedError
