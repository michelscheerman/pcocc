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
"""Tracking of host network resources for rollback.

Keeps track of node network configuration changes performed for each
virtual cluster (the *ref*) and rolls them back once a cluster is no
longer active: resources whose refs are all inactive are deleted in
reverse creation order. State is persisted in a sqlite database
(replacing the legacy shelve store).
"""
import json
import logging
import os
import signal
import sqlite3
from collections.abc import Iterable
from typing import Callable, ClassVar, Optional

from ..errors import PcoccError
from ..util.proc import CommandRunner


class NetworkSetupError(PcoccError):
    def __init__(self, error: str):
        super().__init__('Failed to setup network on node: ' + error)


class Trackable:
    """A host resource which can be rolled back by the tracker.

    Subclasses are reconstructable from their ``dump_args`` so that a
    later process (e.g. the cleanup at job exit) can delete resources
    created by an earlier one.
    """

    # Registry of trackable types, populated at class definition
    _types: ClassVar[dict[str, 'type[Trackable]']] = {}

    def __init_subclass__(cls, **kwargs: object):
        super().__init_subclass__(**kwargs)
        Trackable._types[cls.__name__] = cls

    def __init__(self, runner: CommandRunner):
        self.runner = runner

    @property
    def kind(self) -> str:
        return type(self).__name__

    def dump_args(self) -> dict:
        """Constructor arguments needed to rebuild this object."""
        raise NotImplementedError

    def ident(self) -> str:
        """Unique identity of the resource within its kind."""
        return json.dumps(self.dump_args(), sort_keys=True)

    async def create(self) -> 'Trackable':
        logging.info('Creating %s %s', self.kind, self.ident())
        return self

    async def delete(self) -> None:
        raise NotImplementedError

    @classmethod
    def from_args(cls, runner: CommandRunner, args: dict) -> 'Trackable':
        return cls(runner=runner, **args)

    @classmethod
    def load(cls, kind: str, runner: CommandRunner,
             args: dict) -> 'Trackable':
        return cls._types[kind].from_args(runner, args)


class Tracker:
    def __init__(self, db_path: str, runner: CommandRunner):
        self.runner = runner
        self._db = sqlite3.connect(db_path)
        self._db.execute(
            'CREATE TABLE IF NOT EXISTS tracked ('
            '  key TEXT PRIMARY KEY,'
            '  idx INTEGER NOT NULL,'
            '  kind TEXT NOT NULL,'
            '  data TEXT NOT NULL,'
            '  refs TEXT NOT NULL)')
        self._db.commit()

        for obj, refs, _ in self.list_objs():
            logging.info('Tracker loaded %s %s (refs: %s)',
                         obj.kind, obj.ident(), sorted(refs))

    def close(self) -> None:
        self._db.close()

    @staticmethod
    def _key(obj: Trackable) -> str:
        return f'{obj.kind},{obj.ident()}'

    def _next_index(self) -> int:
        row = self._db.execute('SELECT MAX(idx) FROM tracked').fetchone()
        return (row[0] or 0) + 1

    def add_ref(self, ref: str, obj: Trackable) -> None:
        """Marks a resource as used by the given cluster ref."""
        key = self._key(obj)
        row = self._db.execute('SELECT refs FROM tracked WHERE key = ?',
                               (key,)).fetchone()
        if row:
            refs = set(json.loads(row[0]))
            refs.add(ref)
            self._db.execute('UPDATE tracked SET refs = ? WHERE key = ?',
                             (json.dumps(sorted(refs)), key))
        else:
            self._db.execute(
                'INSERT INTO tracked (key, idx, kind, data, refs) '
                'VALUES (?, ?, ?, ?, ?)',
                (key, self._next_index(), obj.kind,
                 json.dumps(obj.dump_args()), json.dumps([ref])))
        self._db.commit()

    async def create_with_ref(self, ref: str, obj: Trackable) -> Trackable:
        self.add_ref(ref, obj)
        return await obj.create()

    def list_objs(self, kind: Optional[str] = None
                  ) -> list[tuple[Trackable, 'set[str]', int]]:
        rows = self._db.execute(
            'SELECT kind, data, refs, idx FROM tracked').fetchall()

        result = []
        for row_kind, data, refs, idx in rows:
            if kind is not None and row_kind != kind:
                continue
            obj = Trackable.load(row_kind, self.runner, json.loads(data))
            result.append((obj, set(json.loads(refs)), idx))
        return result

    async def cleanup_ref(self, ref: str) -> None:
        """Deletes resources only referenced by the given ref."""
        await self.reclaim([ref], reverse=True)

    async def reclaim(self, active_refs: Iterable[str],
                      reverse: bool = False) -> None:
        """Deletes resources with no active refs left.

        With ``reverse=False`` the given refs are the active ones and
        anything not referenced by them is a leftover; with
        ``reverse=True`` the given refs are being shut down.
        """
        active = set(active_refs)

        to_reclaim = []
        for obj, refs, idx in self.list_objs():
            if reverse:
                live = refs - active
            else:
                live = refs & active

            if live:
                # Unlike the legacy tracker, prune the dead refs so that
                # shared resources are reclaimed once their last user is
                # cleaned up
                if live != refs:
                    self._db.execute(
                        'UPDATE tracked SET refs = ? WHERE key = ?',
                        (json.dumps(sorted(live)), self._key(obj)))
            else:
                to_reclaim.append((obj, idx))

        # Tear down in reverse creation order
        for obj, _idx in sorted(to_reclaim, key=lambda x: x[1],
                                reverse=True):
            try:
                await obj.delete()
                if reverse:
                    logging.info('Deleted %s %s', obj.kind, obj.ident())
                else:
                    logging.warning('Deleted leftover %s %s', obj.kind,
                                    obj.ident())
            except Exception as err:
                logging.warning('Failed to delete %s %s: %s', obj.kind,
                                obj.ident(), err)

            self._db.execute('DELETE FROM tracked WHERE key = ?',
                             (self._key(obj),))
        self._db.commit()


def find_free_port(tracker: Tracker, min_port: int, max_port: int) -> int:
    """Finds the first port in the range not already tracked."""
    allocated = set()
    for obj, _, _ in tracker.list_objs('NetPort'):
        allocated.add(obj.dump_args()['number'])

    for port in range(min_port, max_port):
        if port not in allocated:
            return port

    raise NetworkSetupError(
        f'no free port in range {min_port}-{max_port}')


class NetPort(Trackable):
    """Reserves a host port number (e.g. for reverse NAT)."""

    def __init__(self, runner: CommandRunner, number: int):
        super().__init__(runner)
        self.number = number

    def dump_args(self) -> dict:
        return {'number': self.number}

    async def create(self) -> 'NetPort':
        await super().create()
        return self

    async def delete(self) -> None:
        pass


class PidDaemon(Trackable):
    """A daemon identified by its pid file, killed at teardown."""

    def __init__(self, runner: CommandRunner, pid_file: str):
        super().__init__(runner)
        self.pid_file = pid_file

    def dump_args(self) -> dict:
        return {'pid_file': self.pid_file}

    async def create(self) -> 'PidDaemon':
        await super().create()
        return self

    async def delete(self) -> None:
        if not os.path.isfile(self.pid_file):
            return
        with open(self.pid_file) as f:
            pid = f.read().strip()
        try:
            os.kill(int(pid), signal.SIGKILL)
        except (OSError, ValueError):
            pass
        os.remove(self.pid_file)


ObjFactory = Callable[[CommandRunner, dict], Trackable]
