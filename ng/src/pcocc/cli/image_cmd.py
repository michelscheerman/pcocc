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
"""Image repository commands (read-only subset for now)."""
import datetime
from typing import Optional

import click

from ..context import Context
from .ui import console, print_table


def _load(context: Context) -> Context:
    context.load()
    context.load_user()
    return context


def _str_time(timestamp: float) -> str:
    return datetime.datetime.fromtimestamp(timestamp).strftime(
        '%Y-%m-%d %H:%M:%S')


@click.group()
def image() -> None:
    """List and manage images."""


@image.command(name='list', short_help='List images in repositories')
@click.option('-R', '--repo', type=str,
              help='Restrict image list to a repository')
@click.argument('regex', nargs=1, type=str, default='')
@click.pass_obj
def image_list(context: Context, regex: str, repo: Optional[str]) -> None:
    """List images in configured repositories.

    If REGEX is provided, only images whose name match the provided
    regular expression are shown.
    """
    _load(context)

    if repo:
        repo_list = [repo]
    else:
        repo_list = [r.name for r in context.images.list_repos()]

    for repo_name in repo_list:
        img_list = context.images.find(regex, repo_name)
        if not img_list:
            continue

        console.print(f'[blue bold]{repo_name.capitalize()} images:[/blue bold]')

        rows = []
        for name in sorted(img_list):
            revs: dict[int, dict] = img_list[name]
            top = revs[max(revs.keys())]
            rows.append((name, top['kind'], str(max(revs.keys())),
                         top['repo'], top['owner'],
                         _str_time(top['timestamp'])))

        print_table(['name', 'type', 'revision', 'repo', 'owner', 'date'],
                    rows)
        console.print()


@image.command(name='show', short_help='Show details for an image')
@click.argument('image_uri', metavar='IMAGE', nargs=1, type=str)
@click.pass_obj
def image_show(context: Context, image_uri: str) -> None:
    _load(context)

    meta, data_path = context.images.get_image(image_uri)

    print_table(['attribute', 'value'], [
        ('name', meta['name']),
        ('kind', meta['kind']),
        ('revision', str(meta['revision'])),
        ('repo', meta['repo']),
        ('owner', meta['owner']),
        ('date', _str_time(meta['timestamp'])),
        ('data blobs', str(len(meta['data_blobs']))),
        ('path', data_path),
    ])

    revisions = context.images.image_revisions(image_uri)
    console.print()
    console.print('Available revisions: {}'.format(
        ', '.join(str(r) for r in sorted(revisions))))


@image.group(name='repo')
def image_repo() -> None:
    """Manage image repositories."""


@image_repo.command(name='list', short_help='List pcocc image repositories')
@click.pass_obj
def image_repo_list(context: Context) -> None:
    _load(context)

    rows = [(store.name, store.path)
            for store in context.images.list_repos()]
    print_table(['name', 'path'], rows)
