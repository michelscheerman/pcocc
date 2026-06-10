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
"""VM template definitions with inheritance and per-user overrides."""
import enum
import os
import re
import time
from collections.abc import Iterator
from typing import Any, Callable, Optional

from ..errors import InvalidConfigurationError
from .loader import load_yaml_file
from .resources import ResSet, ResSetConfig


class DriveImageType(enum.Enum):
    NONE = 'none'
    REPO = 'repo'
    DIR = 'dir'


# For each valid setting: is it required, what is the default value and
# is it inheritable
TEMPLATE_SETTINGS: dict[str, tuple[bool, Any, bool]] = {
    'image': (False, None, True),
    'resource-set': (True, None, True),
    'custom-args': (False, [], True),
    'qemu-bin': (False, None, True),
    'nic-model': (False, None, True),
    'mount-points': (False, [], True),
    'user-data': (False, None, True),
    'instance-id': (False, None, True),
    'inherits': (False, None, True),
    'full-node': (False, False, True),
    'bind-vcpus': (False, True, True),
    'emulator-cores': (False, 0, True),
    'disk-cache': (False, 'unsafe', True),
    'disk-model': (False, 'virtio', True),
    'machine-type': (False, 'pc', True),
    'remote-display': (False, None, True),
    'description': (False, '', False),
    'persistent-drives': (False, {}, True),
    'placeholder': (False, False, False),
}

PathResolver = Callable[[str], str]


class TemplateConfig:
    """Manages the VM template definitions.

    Holds a :class:`Template` for each defined template, plus a
    placeholder template per resource set so that plain resource sets can
    be instantiated directly.
    """

    def __init__(self, rsets: ResSetConfig, resolve_path: PathResolver):
        self._templates: dict[str, Template] = {}
        self.rsets = rsets
        self.resolve_path = resolve_path
        # Image manager providing get_image(uri); attached by the loader
        # once repositories are configured
        self.images: Optional[Any] = None

    def load(self, filename: str, source_type: Optional[str] = None,
             required: bool = True) -> None:
        """Loads a template configuration file."""
        tpl_config = load_yaml_file(filename, required=required)

        # Define an empty template corresponding to each resource set
        for rset in self.rsets:
            name = self.resource_template(rset)
            if name not in self._templates:
                self._templates[name] = Template(
                    self, name, {'resource-set': rset, 'placeholder': True},
                    None, None)

        if not tpl_config:
            return

        for name, tpl_attr in tpl_config.items():
            if name[0] == '_':
                raise InvalidConfigurationError(
                    f"template name '{name}' is "
                    'restricted (starts with _)')
            if name in self._templates:
                raise InvalidConfigurationError(
                    f"template name '{name}' is "
                    f'already in use (defined in {self._templates[name].source} and {filename})')

            for setting in tpl_attr:
                if setting not in TEMPLATE_SETTINGS:
                    raise InvalidConfigurationError(
                        f"template '{name}' has unknown setting '{setting}'")

            self._templates[name] = Template(self, name, tpl_attr,
                                             filename, source_type)

        # Finish validation once everything has been loaded
        for tpl in self._templates.values():
            if not tpl.placeholder:
                tpl.validate()

    def populate_image_templates(self, images: dict[str, dict[int, dict]]) -> None:
        """Defines an implicit template for each image in the repositories."""
        # Only add auto templates if we have a default resource set
        if not self.rsets.default_rset:
            return

        for revs in images.values():
            rev = max(revs.keys())
            name = revs[rev]['name']
            if name not in self._templates:
                self._templates[name] = Template(
                    self, name, {'image': revs[rev]['repo'] + ':' + name},
                    None, None)

    @staticmethod
    def resource_template(rset: str) -> str:
        return '___' + rset

    def __getitem__(self, name: str) -> 'Template':
        return self._templates[name]

    def __contains__(self, name: str) -> bool:
        return name in self._templates

    def __iter__(self) -> Iterator[str]:
        return iter(self._templates)

    def __len__(self) -> int:
        return len(self._templates)

    def values(self) -> Iterator['Template']:
        return iter(self._templates.values())


class Template:
    """A single template definition.

    Inheritance is automatically managed when accessing attributes:
    setting names use dashes in YAML and underscores as attributes
    (``disk-cache`` -> ``tpl.disk_cache``).
    """

    def __init__(self, config: TemplateConfig, name: str,
                 settings: dict[str, Any], source_file: Optional[str],
                 source_type: Optional[str]):
        self.name = name
        self.settings = settings
        self.validated = False
        self.source = source_file
        self.source_type = source_type
        self._config = config

    @property
    def rset(self) -> ResSet:
        resource_set = self.resource_set
        try:
            return self._config.rsets[resource_set]
        except KeyError:
            raise InvalidConfigurationError(
                f"template '{self.name}' has an "
                f"invalid resource set: '{resource_set}'") from None

    def __getattr__(self, attr: str) -> Any:
        # Attributes cannot have dashes so we convert to underscore
        user_attr = attr.replace('_', '-')
        try:
            required, default, heritable = TEMPLATE_SETTINGS[user_attr]
        except KeyError:
            raise AttributeError(attr) from None

        # Resource sets are a special case where we may have a default
        # value depending on the configuration
        if user_attr == 'resource-set' and self._config.rsets.default_rset:
            required = False
            default = self._config.rsets.default_rset

        if user_attr in self.settings:
            if self.settings[user_attr] is None:
                return default
            return self.settings[user_attr]

        parent = self._parent_template()
        if heritable and parent:
            return getattr(parent, attr)

        if required:
            raise InvalidConfigurationError(
                f"template '{self.name}' has no "
                f"'{user_attr}' setting")
        return default

    def describe(self) -> list[tuple[str, bool, str]]:
        """Returns (setting, inherited, value) rows for display."""
        if self.placeholder:
            raise InvalidConfigurationError('restricted template name')

        rows = []
        for setting, (_, default, _) in TEMPLATE_SETTINGS.items():
            # Dont show settings with default value
            if setting not in self.settings and getattr(
                    self, setting.replace('-', '_')) == default:
                continue

            inherited = setting not in self.settings
            value = str(getattr(self, setting.replace('-', '_')))
            rows.append((setting, inherited, value))

        try:
            image_file, revision = self.resolve_image()
            assert image_file is not None
            rows.append(('image-revision', False,
                         f'{revision} ({time.ctime(os.path.getmtime(image_file))})'))
        except Exception:
            rows.append(('image-revision', False, 'N/A'))

        return rows

    def image_type(self) -> DriveImageType:
        if self.image is None:
            return DriveImageType.NONE

        image = self._config.resolve_path(self.image)

        # Historically images could only be stored in folders. Since you
        # almost always needed absolute paths we now enforce it and use
        # that as a heuristic to distinguish folders from repositories
        if os.sep in image:
            return DriveImageType.DIR
        return DriveImageType.REPO

    def resolve_image(self) -> tuple[Optional[str], int]:
        image_type = self.image_type()
        if image_type == DriveImageType.NONE:
            return None, 0

        image = self._config.resolve_path(self.image)
        if image_type == DriveImageType.REPO:
            if self._config.images is None:
                raise InvalidConfigurationError(
                    f"template '{self.name}' references repository image '{image}' but "
                    'no repository is configured')
            meta, data = self._config.images.get_image(image)
            return data, meta['revision']

        # Directory based image
        rev_list = []
        try:
            for f in os.listdir(image):
                match = re.match(r'image-rev(\d+)', f)
                if match:
                    rev_list.append(int(match.group(1)))
        except OSError as err:
            raise InvalidConfigurationError(
                f"template '{self.name}' image directory is "
                f'invalid: {err!s} ') from None

        if rev_list:
            revision = sorted(rev_list)[-1]
            image_file = os.path.join(image, f'image-rev{revision}')
        else:
            revision = 0
            image_file = os.path.join(image, 'image')
            if not os.path.isfile(image_file):
                raise InvalidConfigurationError(
                    f"template '{self.name}' image directory "
                    'has no image ')

        return image_file, revision

    def validate(self) -> None:
        """Recursive validation of a template and its parents.

        Should be called once all templates have been loaded.
        """
        if self.validated:
            return

        parent = self._parent_template()
        if parent:
            parent.validate()

        # Validate that the resource set is valid
        _ = self.rset

        if 'persistent-drives' in self.settings:
            self._convert_drives_to_dict()

        # Convert mount-point option from string to newer dict format
        for mount in self.mount_points:
            if not isinstance(self.mount_points[mount], dict):
                path = self.mount_points[mount]
                self.mount_points[mount] = {'path': path}

        # Value for absent image is None but accept YAML representations
        # of False as well
        if 'image' in self.settings and self.settings['image'] is False:
            self.settings['image'] = None

        self.validated = True

    def _convert_drives_to_dict(self) -> None:
        # Convert drives to dict format and set default values
        ordered_drives: dict[str, Any] = {}

        for drive in self.settings['persistent-drives'] or []:
            if isinstance(drive, dict):
                path = next(iter(drive.keys()))
                opts = next(iter(drive.values()))

                opts.setdefault('mmp', True)
                opts.setdefault('cache', 'writeback')
                opts.setdefault('backup', None)

                ordered_drives[path] = opts
            else:
                ordered_drives[drive] = {
                    'mmp': True,
                    'cache': 'writeback',
                    'backup': None,
                }

        self.settings['persistent-drives'] = ordered_drives

    def _parent_template(self) -> Optional['Template']:
        if 'inherits' not in self.settings:
            return None

        try:
            return self._config[self.settings['inherits']]
        except KeyError:
            raise InvalidConfigurationError(
                "template '{}' inherits from "
                "invalid template '{}'".format(
                    self.name, self.settings['inherits'])) from None
