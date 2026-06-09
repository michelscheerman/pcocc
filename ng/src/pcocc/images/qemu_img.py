#  Copyright (C) 2014-2018 CEA/DAM/DIF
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
"""qemu-img operations behind the CommandRunner test seam."""
import json
import os
from typing import Optional

from ..errors import CommandError, PcoccError
from ..util.proc import CommandRunner, default_runner

KNOWN_VM_IMAGE_FORMATS = ['raw', 'qcow2', 'qed', 'vdi', 'vpc', 'vmdk']


def check_qemu_image_fmt(fmt: Optional[str]) -> None:
    if fmt not in KNOWN_VM_IMAGE_FORMATS:
        raise PcoccError(f'VM image format {fmt} not supported')


class QemuImg:
    def __init__(self, runner: Optional[CommandRunner] = None):
        self._runner = runner or default_runner()

    async def info(self, path: str) -> Optional[dict]:
        if not os.path.isfile(path):
            raise PcoccError(f'{path} is not an image file')
        if not os.access(path, os.R_OK):
            raise PcoccError(f'{path} is not readable')

        try:
            result = await self._runner.run(
                ['qemu-img', 'info', '--output=json', path])
        except CommandError:
            return None

        try:
            return json.loads(result.stdout)
        except ValueError:
            return None

    async def image_type(self, path: str) -> Optional[str]:
        data = await self.info(path)
        if data is None:
            return None
        return data.get('format')

    async def backing_file(self, path: str, full: bool = False) -> Optional[str]:
        data = await self.info(path)
        if data is None:
            return None

        res = None
        if full:
            res = data.get('full-backing-filename')
        if not res:
            res = data.get('backing-filename')
        return res

    async def convert(self, src: str, dst: str, src_format: str,
                      dst_format: str) -> None:
        try:
            await self._runner.run(['qemu-img', 'convert',
                                    '-f', src_format, '-O', dst_format,
                                    src, dst])
        except CommandError as err:
            raise PcoccError('Unable to convert image. '
                             'The qemu-img command failed with: '
                             + err.stderr) from None

    async def create(self, path: str, size: str, fmt: str,
                     backing_path: Optional[str] = None) -> None:
        check_qemu_image_fmt(fmt)

        backing_opt: list[str] = []
        if backing_path:
            backing_opt = ['-b', backing_path]

        try:
            await self._runner.run(['qemu-img', 'create', '-f', fmt, *backing_opt, path, size])
        except CommandError as err:
            raise PcoccError('Unable to create image. '
                             'The qemu-img command failed with: '
                             + err.stderr) from None

    async def rebase(self, image: str, backing_file: str = '',
                     unsafe: bool = False) -> None:
        cur_backing_file = await self.backing_file(image)
        if bool(cur_backing_file) == bool(backing_file):
            if not backing_file:
                return
            if cur_backing_file == backing_file:
                return

        unsafe_arg = ['-u'] if unsafe else []
        try:
            await self._runner.run(['qemu-img', 'rebase', *unsafe_arg, '-b', backing_file, image])
        except CommandError as err:
            raise PcoccError('Unable to rebase image. '
                             'The qemu-img command failed with: '
                             + err.stderr) from None
