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
"""Content-addressed object store backing the image repositories.

On-disk layout (byte-compatible with the legacy implementation, existing
user repositories keep working):

    repo_path/
      .config                  # {'version': 1}
      .tmp/                    # staging area for imports
      meta/XX/YYYY...          # YAML metadata, sha256(name + '\\n' + revision)
      data/XX/YYYY...          # image blobs, sha256 of contents
"""
import errno
import getpass
import glob
import hashlib
import logging
import os
import re
import shutil
import tempfile
import time
from typing import Callable, Optional

import pydantic
import yaml

from ..config.loader import load_yaml_file
from ..config.models import ImageMeta, ReposConfig, RepoStoreConfig, format_validation_error
from ..errors import InvalidConfigurationError, ObjectNotFound, PcoccError

PathResolver = Callable[[str], str]


class ObjectStore:
    def __init__(self, path: str, name: str):
        self._path = path
        self._name = name

        self._data_path = os.path.join(self._path, 'data')
        self._meta_path = os.path.join(self._path, 'meta')
        self._tmp_path = os.path.join(self._path, '.tmp')
        self._config_path = os.path.join(self._path, '.config')

        self._init_repodir()

    def _check_path_in_tmp(self, path: str) -> bool:
        real_tmp_path = os.path.realpath(self._tmp_path)
        real_file_path = os.path.realpath(path)

        return real_file_path.startswith(real_tmp_path + os.sep)

    @staticmethod
    def _hash_file(path: str) -> str:
        h = hashlib.sha256()
        with open(path, 'rb', buffering=0) as f:
            while True:
                b = f.read(128 * 1024)
                if not b:
                    break
                h.update(b)
            return h.hexdigest()

    @staticmethod
    def _hash_meta(name: str, revision: int) -> str:
        h = hashlib.sha256()
        h.update(f'{name}\n{revision}'.encode('ascii', 'ignore'))
        return h.hexdigest()

    @property
    def path(self) -> str:
        return self._path

    @property
    def name(self) -> str:
        return self._name

    def get_obj_path(self, obj_type: str, obj_hash: str,
                     check_exists: bool = False,
                     relative: bool = False) -> str:
        if obj_type == 'data':
            base = self._data_path
        elif obj_type == 'meta':
            base = self._meta_path
        else:
            raise PcoccError(f'Bad object type {obj_type}')

        try:
            os.mkdir(os.path.join(base, obj_hash[:2]))
        except OSError as e:
            if e.errno != errno.EEXIST and e.errno != errno.EACCES:
                raise

        if check_exists and not os.path.exists(os.path.join(base,
                                                            obj_hash[:2],
                                                            obj_hash)):
            raise PcoccError(f'Object {obj_hash} not found in repository {self.name}')

        if relative:
            base = os.path.join('../../', obj_type)

        return os.path.join(base, obj_hash[:2], obj_hash)

    def tmp_file(self, ext: Optional[str] = None) -> str:
        fd, path = tempfile.mkstemp(suffix=ext or '', dir=self._tmp_path)
        os.close(fd)
        return path

    def _unlink_and_cleanup_dir(self, path: str) -> None:
        os.unlink(path)
        dirname = os.path.dirname(path)
        if not os.listdir(dirname):
            os.rmdir(dirname)

    def garbage_collect(self) -> None:
        meta = self.load_meta()
        in_use = set()
        for revs in meta.values():
            for m in revs.values():
                for o in m['data_blobs']:
                    in_use.add(o)

        obj_list = glob.glob(os.path.join(self._data_path, '*/*'))

        for o in obj_list:
            if os.path.basename(o) not in in_use:
                logging.info('deleting unused data %s', o)
                self._unlink_and_cleanup_dir(o)

        # Cleanup any leftover tmp file
        tmp_list = glob.glob(os.path.join(self._tmp_path, '*'))
        for t in tmp_list:
            logging.info('deleting leftover tmp file %s', t)
            os.unlink(t)

    def put_data_blob(self, file_path: str,
                      known_hash: Optional[str] = None) -> str:
        if not os.path.isfile(file_path):
            raise PcoccError(f'{file_path} is not a regular file')

        if known_hash:
            h = known_hash
        else:
            h = self._hash_file(file_path)

        target = self.get_obj_path('data', h)

        if os.path.exists(target):
            logging.info('Skipping import of data blob %s '
                         'already in repository', h)
            return h

        if self._check_path_in_tmp(file_path):
            to_move = file_path
        else:
            tmp = self.tmp_file()
            shutil.copyfile(file_path, tmp)
            to_move = tmp

        os.chmod(to_move, 0o444)
        shutil.move(to_move, target)

        return h

    def put_meta(self, name: str, revision: int, kind: str,
                 data_blobs: list[str],
                 custom_meta: Optional[dict] = None) -> dict:
        self._validate_name(name)
        h = self._hash_meta(name, revision)
        target = self.get_obj_path('meta', h)

        meta = {
            'name': name,
            'revision': revision,
            'kind': kind,
            'owner': getpass.getuser(),
            'timestamp': time.time(),
            'data_blobs': data_blobs,
            'custom_meta': custom_meta,
        }

        # Check that all the data blobs referred in the meta data are
        # already in the repo
        for b in data_blobs:
            self.get_obj_path('data', b, True)

        with open(target, 'w') as f:
            yaml.safe_dump(meta, f)

        return meta

    def _read_meta(self, meta_path: str, name: Optional[str],
                   revision: Optional[int]) -> dict:
        if not os.path.isfile(meta_path):
            raise ObjectNotFound(str(name), self._name, revision)

        try:
            with open(meta_path) as f:
                meta = yaml.safe_load(f)
        except OSError as e:
            raise PcoccError(f'Unable to get metadata for {name}: {e}') from None
        except yaml.YAMLError as e:
            raise PcoccError(f'Bad metadata for {name}: {e}') from None

        try:
            ImageMeta.model_validate(meta)
        except pydantic.ValidationError as e:
            raise PcoccError(f'Bad metadata for {name}: {format_validation_error(e)}') from None

        return meta

    def get_meta(self, name: str, revision: Optional[int] = None) -> dict:
        if revision is None:
            revision = max(self.get_revisions(name))
        h = self._hash_meta(name, revision)
        target = self.get_obj_path('meta', h)
        meta = self._read_meta(target, name, revision)
        meta['repo'] = self._name
        return meta

    def get_revisions(self, name: str) -> list[int]:
        try:
            return list(self.load_meta()[name].keys())
        except KeyError:
            raise ObjectNotFound(name, self._name, None) from None

    def load_meta(self) -> dict[str, dict[int, dict]]:
        meta_list = glob.glob(os.path.join(self._meta_path, '*/*'))
        ret: dict[str, dict[int, dict]] = {}
        for meta_path in meta_list:
            meta = self._read_meta(meta_path, None, None)
            meta['repo'] = self._name
            ret.setdefault(meta['name'], {})[meta['revision']] = meta

        return ret

    def delete(self, name: str, revision: Optional[int] = None) -> None:
        if revision is not None:
            revisions = [revision]
        else:
            revisions = self.get_revisions(name)

        for r in revisions:
            h = self._hash_meta(name, r)
            try:
                target = self.get_obj_path('meta', h, check_exists=True)
            except PcoccError:
                raise ObjectNotFound(name, self._name, r) from None
            self._unlink_and_cleanup_dir(target)

    def _validate_repo_config(self) -> None:
        try:
            with open(self._config_path) as f:
                repo_config = yaml.safe_load(f)
            config = RepoStoreConfig.model_validate(repo_config)
        except (yaml.YAMLError, OSError,
                pydantic.ValidationError) as err:
            raise PcoccError(f'Bad repository config file {self._config_path} : {err}') from None

        if config.version != 1:
            raise InvalidConfigurationError(
                f'unsupported repository {self.name} version')

    def _init_repodir(self) -> None:
        if os.path.isdir(self._path):
            self._validate_repo_config()
            return

        if os.path.exists(self._path):
            raise PcoccError(f'Repository path {self._path} is not a directory')

        parent_dir = os.path.dirname(self._path)
        if not os.path.isdir(parent_dir):
            raise PcoccError(f'Invalid repository parent directory {parent_dir}')

        try:
            os.mkdir(self._path)
            os.mkdir(self._data_path)
            os.mkdir(self._meta_path)
            os.mkdir(self._tmp_path)
            with open(self._config_path, 'w') as f:
                yaml.safe_dump({'version': 1}, f)
        except OSError as e:
            raise PcoccError(
                f'Unable to create repository directory {self._path}: {e!s}: ') from None

    @staticmethod
    def _validate_name(name: str) -> None:
        if re.search(r'[^a-zA-Z0-9_\.-]+', name):
            raise PcoccError('Object name contains invalid characters')
        if not name:
            raise PcoccError('Empty object name')


class HierarchObjectStore:
    """Prioritized view over the configured repositories."""

    def __init__(self, resolve_path: PathResolver):
        self._repos: dict[str, dict] = {}
        self._resolve_path = resolve_path

    def load_repos(self, repo_config_file: str, tag: Optional[str]) -> None:
        repo_config = load_yaml_file(repo_config_file)

        try:
            config = ReposConfig.model_validate(repo_config)
        except pydantic.ValidationError as err:
            raise InvalidConfigurationError(
                format_validation_error(err)) from None

        for repo in config.repos:
            if repo.name in self._repos:
                raise InvalidConfigurationError(
                    f'Duplicate repository: {repo.name}')

            self._repos[repo.name] = {
                'name': repo.name,
                'path': repo.path,
                'tag': tag,
                'store': ObjectStore(self._resolve_path(repo.path),
                                     repo.name),
            }

    @property
    def default_repo(self) -> str:
        try:
            return next(iter(self._repos.values()))['name']
        except StopIteration:
            raise InvalidConfigurationError('No repository configured') from None

    def get_repo(self, repo_name: Optional[str]) -> ObjectStore:
        if repo_name:
            try:
                return self._repos[repo_name]['store']
            except KeyError:
                raise PcoccError(
                    f'Unknown repository {repo_name}') from None

        try:
            return next(iter(self._repos.values()))['store']
        except StopIteration:
            raise InvalidConfigurationError('No repository configured') from None

    def list_repos(self, tag: Optional[str] = None) -> list[ObjectStore]:
        return [r['store'] for r in self._repos.values()
                if not tag or r['tag'] == tag]

    def get_meta(self, name: str, revision: Optional[int] = None,
                 repo: Optional[str] = None) -> dict:
        if repo:
            return self.get_repo(repo).get_meta(name, revision)

        for r in self._repos.values():
            try:
                return r['store'].get_meta(name, revision)
            except ObjectNotFound:
                pass

        raise ObjectNotFound(name, repo, revision)

    def get_revisions(self, name: str,
                      repo: Optional[str] = None) -> list[int]:
        if repo:
            return self.get_repo(repo).get_revisions(name)

        for r in self._repos.values():
            try:
                return r['store'].get_revisions(name)
            except ObjectNotFound:
                pass

        raise ObjectNotFound(name, repo, None)

    def load_meta(self,
                  repo: Optional[str] = None) -> dict[str, dict[int, dict]]:
        if repo:
            return self.get_repo(repo).load_meta()

        glob_meta: dict[str, dict[int, dict]] = {}
        for r in reversed(list(self._repos.values())):
            glob_meta.update(r['store'].load_meta())

        return glob_meta
