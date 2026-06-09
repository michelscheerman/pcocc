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
"""Validated view of the networks.yaml configuration.

The runtime network implementations (Open vSwitch, SR-IOV, ...) live in
:mod:`pcocc.net`; this module only validates and exposes the typed
configuration entries they are built from.
"""
from collections.abc import Iterator

from ..errors import InvalidConfigurationError
from .loader import load_yaml_file
from .models import NetworkConfigEntry, validate_network_entry


class VNetworkConfig:
    """Manages the network configuration (networks.yaml)."""

    def __init__(self) -> None:
        self._networks: dict[str, NetworkConfigEntry] = {}

    def load(self, filename: str) -> None:
        net_config = load_yaml_file(filename)
        if net_config is None:
            return

        if not isinstance(net_config, dict):
            raise InvalidConfigurationError(
                'networks configuration must be a mapping of network names')

        for name, net_attr in net_config.items():
            self._networks[name] = validate_network_entry(name, net_attr)

    def __getitem__(self, name: str) -> NetworkConfigEntry:
        return self._networks[name]

    def __contains__(self, name: str) -> bool:
        return name in self._networks

    def __iter__(self) -> Iterator[str]:
        return iter(self._networks)

    def __len__(self) -> int:
        return len(self._networks)
