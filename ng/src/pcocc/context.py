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
"""Aggregated pcocc configuration and runtime handles.

Replaces the legacy ``Config`` singleton: a :class:`Context` is built
explicitly (usually by the CLI) and passed to the components that need
it.
"""
import logging
import os
from typing import Optional

from .config import loader
from .config.networks import VNetworkConfig
from .config.resources import ResSetConfig
from .config.templates import TemplateConfig
from .images.manager import ImageMgr
from .kvstore.base import KeyStore
from .util.proc import CommandRunner, default_runner

DEFAULT_CONF_DIR = '/etc/pcocc'
DEFAULT_USER_CONF_DIR = '%homedir/.pcocc/'


def system_conf_dir() -> str:
    return os.environ.get('PCOCC_CONFIG_DIR', DEFAULT_CONF_DIR)


def user_conf_dir() -> str:
    return os.environ.get('PCOCC_USER_CONF_DIR', DEFAULT_USER_CONF_DIR)


class Context:
    def __init__(self, runner: Optional[CommandRunner] = None,
                 warn_func: Optional[object] = None):
        self.runner = runner or default_runner()
        self.vnets = VNetworkConfig()
        self.rsets = ResSetConfig()
        self.tpls = TemplateConfig(self.rsets, self.resolve_path)
        self.images = ImageMgr(self.resolve_path, self.runner)

        # Initialized later depending on the configuration and milestone
        self.kvstore: Optional[KeyStore] = None
        self.batch = None  # type: Optional[object]

        self.conf_dir = system_conf_dir()
        self.user_conf_dir: Optional[str] = None
        self.verbose = 0

        # Values for cluster-dependent path placeholders, populated once
        # a cluster/batch context is known
        self.path_values: dict[str, str] = {}

    def resolve_path(self, path: str) -> str:
        return loader.resolve_path(path, self.path_values)

    def load(self, conf_dir: Optional[str] = None) -> None:
        """Loads the system-wide configuration."""
        if conf_dir is not None:
            self.conf_dir = conf_dir

        logging.debug('Loading system config from %s', self.conf_dir)
        self.vnets.load(os.path.join(self.conf_dir, 'networks.yaml'))
        self.rsets.load(os.path.join(self.conf_dir, 'resources.yaml'))
        self.tpls.load(os.path.join(self.conf_dir, 'templates.yaml'), 'system')

    def load_user(self, user_dir: Optional[str] = None) -> None:
        """Loads the per-user configuration and image repositories."""
        logging.debug('Loading user config')
        self.user_conf_dir = self.resolve_path(user_dir or user_conf_dir())

        self.tpls.load(os.path.join(self.user_conf_dir, 'templates.yaml'),
                       'user', required=False)

        tpl_dir = os.path.join(self.user_conf_dir, 'templates.d')
        if os.path.isdir(tpl_dir):
            for tpl_file in sorted(os.listdir(tpl_dir)):
                if tpl_file.endswith('.yaml'):
                    self.tpls.load(os.path.join(tpl_dir, tpl_file),
                                   'user', required=False)

        user_repos_path = os.path.join(self.user_conf_dir, 'repos.yaml')
        if os.path.exists(user_repos_path):
            self.images.load_repos(user_repos_path, 'user')

        system_repos_path = os.path.join(self.conf_dir, 'repos.yaml')
        if os.path.exists(system_repos_path):
            self.images.load_repos(system_repos_path, 'global')

        self.tpls.images = self.images
        self.tpls.populate_image_templates(self.images.find())
