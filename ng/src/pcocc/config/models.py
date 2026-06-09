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
"""Pydantic models for the pcocc YAML configuration files.

These replace the legacy jsonschema documents. Validation errors are
converted to :class:`InvalidConfigurationError` with messages compatible
with the legacy wording where tools and tests depend on it.
"""
import re
from typing import Any, Literal, Optional, Union

import pydantic
from pydantic import BaseModel, ConfigDict, Field

from ..errors import InvalidConfigurationError

NETWORK_NAME_RE = re.compile(r'^[a-zA-Z][a-zA-Z_0-9-]*$')

CIDR_PATTERN = r'^([0-9]{1,3}\.){3}[0-9]{1,3}/[0-9]{1,2}$'
IP_PATTERN = r'^([0-9]{1,3}\.){3}[0-9]{1,3}$'
MAC_PREFIX_PATTERN = r'^([0-9a-fA-F]{2}:){0,3}[0-9a-fA-F]{2}$'
DEV_PREFIX_PATTERN = r'^([a-zA-Z][a-zA-Z_0-9]{0,7})$'
PKEY_PATTERN = r'^0x[0-9a-zA-Z]{4}$'


class _SettingsModel(BaseModel):
    model_config = ConfigDict(extra='forbid', populate_by_name=True)


class ReverseNatSettings(_SettingsModel):
    model_config = ConfigDict(extra='allow', populate_by_name=True)

    vm_port: int = Field(default=22, alias='vm-port')
    min_host_port: Optional[int] = Field(default=None, alias='min-host-port')
    max_host_port: Optional[int] = Field(default=None, alias='max-host-port')


class EthernetSettings(_SettingsModel):
    dev_prefix: str = Field(alias='dev-prefix', pattern=DEV_PREFIX_PATTERN)
    ext_network: str = Field(default='10.201.0.0/16', alias='ext-network',
                             pattern=CIDR_PATTERN)
    int_network: str = Field(default='10.200.0.0/16', alias='int-network',
                             pattern=CIDR_PATTERN)
    mac_prefix: str = Field(default='52:54:00', alias='mac-prefix',
                            pattern=MAC_PREFIX_PATTERN)
    host_if_suffix: str = Field(default='', alias='host-if-suffix')
    mtu: int = 1500
    domain_name: Optional[str] = Field(default=None, alias='domain-name')
    dns_search: Optional[str] = Field(default=None, alias='dns-search')
    dns_server: Optional[str] = Field(default=None, alias='dns-server',
                                      pattern=IP_PATTERN)
    ntp_server: Optional[str] = Field(default=None, alias='ntp-server')
    reverse_nat: Optional[ReverseNatSettings] = Field(default=None,
                                                      alias='reverse-nat')
    network_layer: Literal['L3', 'L2'] = Field(default='L3',
                                               alias='network-layer')
    gateway: Literal['local-nat'] = 'local-nat'
    allow_outbound: str = Field(default='all', alias='allow-outbound')


class InfinibandSettings(_SettingsModel):
    host_device: str = Field(alias='host-device')
    min_pkey: str = Field(alias='min-pkey', pattern=PKEY_PATTERN)
    max_pkey: str = Field(alias='max-pkey', pattern=PKEY_PATTERN)
    opensm_daemon: str = Field(alias='opensm-daemon')
    opensm_partition_cfg: str = Field(alias='opensm-partition-cfg')
    opensm_partition_tpl: str = Field(alias='opensm-partition-tpl')
    license: Optional[str] = None


class HostIBSettings(_SettingsModel):
    host_device: str = Field(alias='host-device')


class BridgedSettings(_SettingsModel):
    host_bridge: str = Field(alias='host-bridge')
    tap_prefix: str = Field(alias='tap-prefix')
    mtu: int = 1500


class GenPCISettings(_SettingsModel):
    host_device_addrs: list[str] = Field(alias='host-device-addrs')
    host_driver: str = Field(alias='host-driver')


class NetworkConfigEntry(BaseModel):
    """One network definition (a name entry in networks.yaml)."""
    model_config = ConfigDict(extra='forbid')

    type: str
    settings: Union[EthernetSettings, InfinibandSettings, HostIBSettings,
                    BridgedSettings, GenPCISettings]


# Maps the user-visible network type (and its aliases) to the canonical
# type name and the settings model validating it.
NETWORK_TYPES: dict[str, type[_SettingsModel]] = {
    'ethernet': EthernetSettings,
    'eth': EthernetSettings,
    'infiniband': InfinibandSettings,
    'ib': InfinibandSettings,
    'host-infiniband': HostIBSettings,
    'hostib': HostIBSettings,
    'bridged': BridgedSettings,
    'bridged-ethernet': BridgedSettings,
    'genericpci': GenPCISettings,
}


class ResSetEntry(BaseModel):
    model_config = ConfigDict(extra='forbid')

    networks: Optional[list[str]] = None
    default: bool = False


class RepoEntry(BaseModel):
    model_config = ConfigDict(extra='forbid')

    name: str
    path: str


class ReposConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    repos: list[RepoEntry]


class RepoStoreConfig(BaseModel):
    """The .config file at the root of an object store repository."""
    model_config = ConfigDict(extra='forbid')

    version: int


class ImageMeta(BaseModel):
    """Metadata for one object revision in an image repository."""
    model_config = ConfigDict(extra='forbid')

    name: str
    revision: int
    data_blobs: list[str]
    kind: str
    owner: str
    timestamp: float
    description: Optional[str] = None
    custom_meta: Optional[dict[str, Any]] = None


class EtcdSettings(BaseModel):
    # The legacy schema tolerated site-specific extra keys here
    model_config = ConfigDict(extra='allow', populate_by_name=True)

    etcd_servers: list[str] = Field(alias='etcd-servers')
    etcd_client_port: int = Field(default=2379, alias='etcd-client-port')
    etcd_protocol: Literal['http', 'https'] = Field(default='http',
                                                    alias='etcd-protocol')
    etcd_ca_cert: Optional[str] = Field(default=None, alias='etcd-ca-cert')
    etcd_auth_type: Literal['password', 'munge', 'none'] = Field(
        default='password', alias='etcd-auth-type')


class BatchConfig(BaseModel):
    model_config = ConfigDict(extra='forbid')

    type: Literal['slurm', 'local']
    settings: EtcdSettings


def format_validation_error(err: pydantic.ValidationError) -> str:
    """Renders a pydantic error with legacy-compatible wording."""
    messages = []
    for e in err.errors():
        if e['type'] == 'extra_forbidden':
            messages.append("Additional properties are not allowed "
                            "('{}' was unexpected)".format(e['loc'][-1]))
        elif e['type'] == 'missing':
            messages.append("'{}' is a required property".format(e['loc'][-1]))
        else:
            loc = '.'.join(str(component) for component in e['loc'])
            messages.append('{}: {}'.format(loc, e['msg']))
    return '\n'.join(messages)


def validate_network_entry(name: str, attrs: object) -> NetworkConfigEntry:
    """Validates one networks.yaml entry, raising legacy-worded errors."""
    if not NETWORK_NAME_RE.match(name):
        raise InvalidConfigurationError(
            f"'{name}' is not a valid network name")

    if not isinstance(attrs, dict):
        raise InvalidConfigurationError(
            f"network '{name}' must be a mapping with "
            "'type' and 'settings'")

    ntype = attrs.get('type')
    if ntype not in NETWORK_TYPES:
        raise InvalidConfigurationError(
            f"'{ntype}' is not one of {sorted(NETWORK_TYPES.keys())}")

    extra_keys = set(attrs.keys()) - {'type', 'settings'}
    if extra_keys:
        raise InvalidConfigurationError(
            "Additional properties are not allowed "
            f"('{sorted(extra_keys)[0]}' was unexpected)")

    settings_model = NETWORK_TYPES[ntype]
    try:
        settings = settings_model.model_validate(attrs.get('settings') or {})
    except pydantic.ValidationError as err:
        raise InvalidConfigurationError(
            f"network '{name}': {format_validation_error(err)}") from None

    return NetworkConfigEntry.model_construct(type=ntype, settings=settings)
