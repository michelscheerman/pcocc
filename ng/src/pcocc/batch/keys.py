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
"""Key/value store path schema.

The four namespaces are carried over verbatim from the legacy etcd v2
layout so existing deployments keep their data:

  - global keys are global to the whole physical cluster, cluster keys
    are per virtual cluster/job;
  - user keys are writable by the user, standard keys only by root.
"""
from typing import Optional

GLOBAL = 'global'
GLOBAL_USER = 'global/user'
CLUSTER = 'cluster'
CLUSTER_USER = 'cluster/user'

KEY_SCOPES = (GLOBAL, GLOBAL_USER, CLUSTER, CLUSTER_USER)


def is_user_scope(scope: str) -> bool:
    return scope.endswith('user')


def is_cluster_scope(scope: str) -> bool:
    return scope.startswith('cluster')


def key_path(scope: str, key: str, user: Optional[str] = None,
             batchid: Optional[int] = None) -> str:
    """Returns the absolute store path of a key in a scope."""
    if scope == GLOBAL:
        return f'/pcocc/global/{key}'
    if scope == GLOBAL_USER:
        assert user is not None
        return f'/pcocc/global/users/{user}/{key}'
    if scope == CLUSTER:
        assert batchid is not None
        return f'/pcocc/cluster/{batchid}/{key}'
    if scope == CLUSTER_USER:
        assert user is not None and batchid is not None
        return f'/pcocc/cluster/users/{user}/{batchid}/{key}'

    raise KeyError(scope)
