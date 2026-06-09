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
"""YAML loading and path placeholder resolution helpers."""
import errno
import getpass
import os
import string
from os.path import expanduser
from typing import Any, ClassVar, Optional

import yaml

from ..errors import InvalidConfigurationError


class TemplatePath(string.Template):
    """Path placeholders of the form %var or %{braced:var}."""
    delimiter = '%'
    # string.Template compiles this str into the pattern regex; typeshed
    # types the attribute as the compiled form only
    pattern: ClassVar[Any] = r"""
    \%(?:
      (?P<escaped>\%)             |   # Escape sequence of two delimiters
      (?P<named>[_a-z][_a-z0-9]*) |   # delimiter and a Python identifier
      {(?P<braced>.*?)}           |   # delimiter and a braced identifier
      (?P<invalid>)                   # Other ill-formed delimiter exprs
    )
    """


def load_yaml_file(filename: str, required: bool = True) -> Optional[Any]:
    """Loads a YAML config file.

    Returns None when the file is missing and not required. Errors keep
    the underlying YAML/OS message (tests and users rely on the line
    numbers in YAML syntax errors).
    """
    try:
        with open(filename) as stream:
            return yaml.safe_load(stream)
    except yaml.YAMLError as err:
        raise InvalidConfigurationError(str(err)) from None
    except OSError as err:
        if required or err.errno != errno.ENOENT:
            raise InvalidConfigurationError(str(err)) from None
        return None


def resolve_path(path: str, extra_values: Optional[dict[str, str]] = None) -> str:
    """Resolves a path from a custom template string.

    %{env:ENVVAR}   is expanded to the content of the environment variable
    %{clusterdir}   to a temporary directory storing per-cluster data
    %{vm_rank}      to the rank of the virtual machine
    %{user}         to the current user name
    %{homedir}      to the home directory of the current user
    %{clusterowner} to the user name of the cluster owner

    Cluster/VM-dependent values are supplied through ``extra_values`` by
    callers holding the relevant context.
    """
    tpl = TemplatePath(path)
    tplvalues: dict[str, str] = {}

    for key, val in os.environ.items():
        tplvalues[f'env:{key}'] = val

    tplvalues['homedir'] = expanduser('~')
    tplvalues['user'] = getpass.getuser()

    if extra_values:
        tplvalues.update(extra_values)

    return expanduser(tpl.safe_substitute(tplvalues))
