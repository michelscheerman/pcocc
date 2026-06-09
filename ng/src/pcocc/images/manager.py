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
"""Image management on top of the object store repositories."""
import logging
import os
import re
from typing import Callable, Optional

from ..errors import ObjectNotFound, PcoccError
from ..util.proc import CommandRunner
from .qemu_img import KNOWN_VM_IMAGE_FORMATS, QemuImg, check_qemu_image_fmt
from .store import HierarchObjectStore, ObjectStore, PathResolver

# Invoked with a warning message for non-fatal issues (the CLI displays
# them prominently, library consumers may just log)
WarnFunc = Callable[[str], None]


class ImageMgr:
    def __init__(self, resolve_path: PathResolver,
                 runner: Optional[CommandRunner] = None,
                 warn: Optional[WarnFunc] = None):
        self.object_store = HierarchObjectStore(resolve_path)
        self.qemu_img = QemuImg(runner)
        self._warn = warn or (lambda msg: logging.warning('%s', msg))

    def load_repos(self, conf: str, tag: Optional[str]) -> None:
        self.object_store.load_repos(conf, tag)

    def list_repos(self, tag: Optional[str] = None) -> list[ObjectStore]:
        return self.object_store.list_repos(tag)

    @staticmethod
    def parse_image_uri(image_uri: str) -> tuple[str, Optional[str],
                                                 Optional[int]]:
        s = image_uri.split('@')
        if len(s) == 1:
            revision = None
        else:
            image_uri = '@'.join(s[:-1])
            try:
                revision = int(s[-1])
            except ValueError:
                raise PcoccError(f'Bad revision: {s[-1]}') from None

        s = image_uri.split(':')
        if len(s) == 1:
            repo = None
            image_name = image_uri
        else:
            repo = s[0]
            image_name = s[1]

        return image_name, repo, revision

    def garbage_collect(self, repo: Optional[str]) -> None:
        self.object_store.get_repo(repo).garbage_collect()

    def find(self, regex: Optional[str] = None,
             repo: Optional[str] = None) -> dict[str, dict[int, dict]]:
        meta = self.object_store.load_meta(repo)

        if not regex:
            return meta

        try:
            search = re.compile(regex)
        except re.error as e:
            raise PcoccError(
                f'Could not parse regular expression :{e}') from None

        return {key: value for key, value in meta.items()
                if search.search(key)}

    def get_image(self, image_uri: str,
                  image_revision: Optional[int] = None) -> tuple[dict, str]:
        image_name, repo, revision = self.parse_image_uri(image_uri)

        if image_revision is not None:
            revision = image_revision

        logging.info('pcocc repo: locating %s in %s', image_name, repo)

        meta = self.object_store.get_meta(image_name, revision=revision,
                                          repo=repo)

        return meta, self.object_store.get_repo(meta['repo']).get_obj_path(
            'data', meta['data_blobs'][-1])

    def image_revisions(self, uri: str) -> list[int]:
        image_name, repo_name, _ = self.parse_image_uri(uri)
        return self.object_store.get_revisions(image_name, repo_name)

    def delete_image(self, uri: str) -> None:
        name, repo, revision = self.parse_image_uri(uri)
        self.object_store.get_repo(repo).delete(name, revision)

    def prepare_vm_import(self, dst_uri: str) -> str:
        _, dst_repo, _ = self.parse_image_uri(dst_uri)
        return self.object_store.get_repo(dst_repo).tmp_file(ext='.qcow2')

    async def add_revision_layer(self, dst_uri: str, path: str) -> dict:
        _, dst_repo, _ = self.parse_image_uri(dst_uri)
        dst_store = self.object_store.get_repo(dst_repo)

        _, tgt_backing_file = self.get_image(dst_uri)
        tgt_backing_blob = os.path.basename(tgt_backing_file)

        cur_backing_file = await self.qemu_img.backing_file(path, full=True)

        if cur_backing_file is None or \
           not os.path.samefile(cur_backing_file, tgt_backing_file):
            logging.info('Rebasing snapshot to preserve chaining...')
            await self.qemu_img.rebase(path, tgt_backing_file, False)

        rel_backing_file = dst_store.get_obj_path('data', tgt_backing_blob,
                                                  True, True)
        await self.qemu_img.rebase(path, rel_backing_file, True)

        meta, _ = self.get_image(dst_uri)
        h = dst_store.put_data_blob(path)
        meta['data_blobs'].append(h)

        return dst_store.put_meta(meta['name'], meta['revision'] + 1,
                                  meta['kind'], meta['data_blobs'],
                                  meta['custom_meta'])

    async def add_revision_full(self, kind: str, dst_uri: str,
                                path: str) -> dict:
        dst_name, dst_repo, _ = self.parse_image_uri(dst_uri)
        dst_store = self.object_store.get_repo(dst_repo)

        if await self.qemu_img.backing_file(path):
            raise PcoccError('Tried to make a full revision with an image '
                             'that has a backing file')

        try:
            meta, _ = self.get_image(dst_uri)
        except ObjectNotFound:
            meta = None

        revision = 0
        if meta:
            revision = meta['revision'] + 1
            if kind != meta['kind']:
                raise PcoccError(
                    'Unable to mix {} and {} image kinds'.format(
                        kind, meta['kind']))

        h = dst_store.put_data_blob(path)
        return dst_store.put_meta(dst_name, revision, kind, [h], {})

    async def import_image(self, kind: str, src_path: str, dst_uri: str,
                           src_fmt: Optional[str] = None) -> dict:
        dst_name, dst_repo, _ = self.parse_image_uri(dst_uri)
        dst_store = self.object_store.get_repo(dst_repo)

        src_path, src_fmt = await self._guess_format(src_path, kind, src_fmt)
        if not os.path.isfile(src_path):
            raise PcoccError(f'{src_path} is not an image file')

        self._check_supported_format(kind, src_fmt)

        self.check_overwrite(dst_uri)

        if kind != 'vm':
            raise PcoccError(f'Unsupported image kind {kind}')

        tmp_path = dst_store.tmp_file(ext='.qcow2')
        if src_fmt != 'qcow2':
            logging.info('Converting image...')
        else:
            logging.info('Copying image...')

        try:
            assert src_fmt is not None
            await self.qemu_img.convert(src_path, tmp_path, src_fmt, 'qcow2')
        except PcoccError as e:
            os.unlink(tmp_path)
            raise PcoccError(f'Failed to import {src_path} : {e}') from None

        logging.info("Storing image in repository '%s' as '%s' ...",
                     dst_store.name, dst_name)
        h = dst_store.put_data_blob(tmp_path)
        return dst_store.put_meta(dst_name, 0, kind, [h], {})

    async def export_image(self, src_uri: str, dst: str,
                           dst_fmt: Optional[str]) -> None:
        meta, _ = self.get_image(src_uri)
        kind = meta['kind']
        dst_path, dst_fmt = await self._guess_format(dst, kind, dst_fmt)
        if os.path.exists(dst_path):
            raise PcoccError(f'File {dst_path} already exists')

        self._check_supported_format(kind, dst_fmt)

        if kind == 'vm':
            src_store = self.object_store.get_repo(meta['repo'])
            assert dst_fmt is not None
            await self.qemu_img.convert(
                src_store.get_obj_path('data', meta['data_blobs'][-1]),
                dst_path, 'qcow2', dst_fmt)

    def copy_image(self, src_uri: str, dst_uri: str) -> dict:
        dst_name, dst_repo, _ = self.parse_image_uri(dst_uri)
        src_meta, _ = self.get_image(src_uri)

        self.check_overwrite(dst_uri)

        src_store = self.object_store.get_repo(src_meta['repo'])
        dst_store = self.object_store.get_repo(dst_repo)

        for b in src_meta['data_blobs']:
            path = src_store.get_obj_path('data', b)
            dst_store.put_data_blob(path, b)

        return dst_store.put_meta(dst_name, 0, src_meta['kind'],
                                  src_meta['data_blobs'],
                                  src_meta['custom_meta'])

    async def resize_image(self, uri: str, new_size: str) -> None:
        meta, src_path = self.get_image(uri)
        repo = self.object_store.get_repo(meta['repo'])

        tmp_path = repo.tmp_file(ext='.qcow2')
        await self.qemu_img.create(tmp_path, new_size, 'qcow2', src_path)
        await self.add_revision_layer(uri, tmp_path)

    def check_overwrite(self, dst_uri: str) -> None:
        dst_name, dst_repo, _ = self.parse_image_uri(dst_uri)

        # Check if we would overwrite or shadow another image
        try:
            dst_meta: Optional[dict] = \
                self.object_store.get_repo(dst_repo).get_meta(dst_name)
        except ObjectNotFound:
            dst_meta = None

        if dst_meta:
            raise PcoccError('Image {} already exists in repo {}'.format(
                dst_name, dst_meta['repo']))

        try:
            dst_meta = self.object_store.get_meta(dst_name)
        except ObjectNotFound:
            dst_meta = None

        if dst_meta:
            self._warn('Warning: an image with name {} already exists '
                       'in another repo ({})'.format(dst_name,
                                                      dst_meta['repo']))

    @staticmethod
    def _check_supported_format(kind: str, fmt: Optional[str]) -> None:
        if kind == 'vm':
            check_qemu_image_fmt(fmt)

    async def _guess_format(self, path: str, kind: str,
                            fmt: Optional[str]) -> tuple[str, Optional[str]]:
        if fmt:
            fmt = fmt.lower()

        # Check if the format was prefixed
        if not fmt:
            spl = path.split(':')
            if len(spl) >= 2:
                fmt = spl[0].lower()
                path = ':'.join(spl[1:])

        # Check if the format was suffixed
        if not fmt:
            fmt = self.extract_extension(path, kind)

        # For VMs we can detect the input file type
        if kind == 'vm' and os.path.exists(path):
            detect = await self.qemu_img.image_type(path)
            if fmt and detect and fmt != detect:
                raise PcoccError(f'Mismatch between specified format {fmt} '
                                 f'and detected format {detect}')
            if detect:
                fmt = detect

        # Default type
        if not fmt and kind == 'vm':
            fmt = 'raw'

        return path, fmt

    @staticmethod
    def extract_extension(in_path: str, kind: str) -> Optional[str]:
        suffix = os.path.splitext(in_path)[-1].lower().replace('.', '')
        if kind == 'vm' and suffix in KNOWN_VM_IMAGE_FORMATS:
            return suffix
        return None
