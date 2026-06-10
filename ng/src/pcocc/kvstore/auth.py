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
"""Per-user etcd credentials and role provisioning.

The privileged node setup path provisions one etcd user and role per
pcocc user, with read/write access to the user's own key prefixes and
read access to the shared ones (the same scheme as the legacy etcd v2
roles). User passwords are cached in ``~/.pcocc/.etcd-password``.
"""
import logging
import os
import secrets
from typing import Optional

from .etcd3 import PERM_READ, PERM_READWRITE, Etcd3KeyStore

ETCD_PASSWORD_BYTES = 16
PASSWORD_FILE = '.etcd-password'


def password_file_path(home_dir: str) -> str:
    return os.path.join(home_dir, '.pcocc', PASSWORD_FILE)


def generate_password() -> str:
    return secrets.token_hex(ETCD_PASSWORD_BYTES)


def load_password(home_dir: str) -> Optional[str]:
    try:
        with open(password_file_path(home_dir)) as f:
            return f.read().strip()
    except OSError:
        return None


def store_password(home_dir: str, password: str) -> None:
    path = password_file_path(home_dir)
    os.makedirs(os.path.dirname(path), mode=0o700, exist_ok=True)

    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o400)
    try:
        os.write(fd, password.encode())
    finally:
        os.close(fd)


def get_or_create_password(home_dir: str) -> str:
    password = load_password(home_dir)
    if password is None:
        password = generate_password()
        store_password(home_dir, password)
    return password


async def provision_user(admin: Etcd3KeyStore, user: str,
                         password: str) -> None:
    """Creates the etcd user and role for a pcocc user.

    Grants (matching the legacy v2 role scheme):
      - read/write on /pcocc/global/users/{user}/ and
        /pcocc/cluster/users/{user}/
      - read on /pcocc/cluster/ and /pcocc/global/public/
    """
    role = f'pcocc-user-{user}'

    logging.info('provisioning etcd credentials for %s', user)

    await admin.add_role(role)
    await admin.grant_role_prefix_permission(
        role, f'/pcocc/global/users/{user}/', PERM_READWRITE)
    await admin.grant_role_prefix_permission(
        role, f'/pcocc/cluster/users/{user}/', PERM_READWRITE)
    await admin.grant_role_prefix_permission(
        role, '/pcocc/cluster/', PERM_READ)
    await admin.grant_role_prefix_permission(
        role, '/pcocc/global/public/', PERM_READ)

    await admin.add_user(user, password)
    await admin.grant_role(user, role)
