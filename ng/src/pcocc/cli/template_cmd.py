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
"""Template management commands."""
import sys

import click

from ..context import Context
from .ui import console, print_table


def _load(context: Context) -> Context:
    context.load()
    context.load_user()
    return context


@click.group()
def template() -> None:
    """List and manage templates."""


@template.command(name='list', short_help='List all templates')
@click.pass_obj
def template_list(context: Context) -> None:
    _load(context)

    for source_type in ('user', 'system'):
        console.print(f'[blue bold]{source_type.capitalize()} templates:[/blue bold]')

        rows = []
        for name in sorted(context.tpls):
            tpl = context.tpls[name]
            if tpl.source_type == source_type:
                rows.append((name, tpl.description, tpl.rset.name,
                             str(tpl.image)))

        print_table(['name', 'description', 'resources', 'image'], rows)
        console.print()


@template.command(name='show', short_help='Show details for a template')
@click.argument('template_name', metavar='TEMPLATE', nargs=1)
@click.pass_obj
def template_show(context: Context, template_name: str) -> None:
    _load(context)

    try:
        tpl = context.tpls[template_name]
    except KeyError:
        click.secho('Template not found: ' + template_name,
                    fg='red', err=True)
        sys.exit(-1)

    rows = [(setting, 'Yes' if inherited else 'No', value)
            for setting, inherited, value in tpl.describe()]
    print_table(['attribute', 'inherited', 'value'], rows)
