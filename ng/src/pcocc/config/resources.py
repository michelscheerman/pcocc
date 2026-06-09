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
"""Resource sets group networks for use by VM templates."""
from collections.abc import Iterator
from typing import Optional

import pydantic

from ..errors import InvalidConfigurationError
from .loader import load_yaml_file
from .models import ResSetEntry, format_validation_error


class ResSet:
    def __init__(self, name: str, networks: list[str]):
        self.name = name
        self.networks = networks


class ResSetConfig:
    """Manages the resource set definitions (resources.yaml)."""

    def __init__(self) -> None:
        self._rsets: dict[str, ResSet] = {}
        self.default_rset: Optional[str] = None

    def load(self, filename: str) -> None:
        res_config = load_yaml_file(filename)
        if not res_config:
            return

        for name, res_attr in res_config.items():
            try:
                entry = ResSetEntry.model_validate(res_attr)
            except pydantic.ValidationError as err:
                raise InvalidConfigurationError(
                    f"resource set '{name}': {format_validation_error(err)}") from None

            self._rsets[name] = ResSet(name, entry.networks or [])
            if entry.default:
                if self.default_rset:
                    raise InvalidConfigurationError(
                        'multiple default resource sets configured')
                self.default_rset = name

    def __getitem__(self, name: str) -> ResSet:
        return self._rsets[name]

    def __contains__(self, name: str) -> bool:
        return name in self._rsets

    def __iter__(self) -> Iterator[str]:
        return iter(self._rsets)

    def __len__(self) -> int:
        return len(self._rsets)
