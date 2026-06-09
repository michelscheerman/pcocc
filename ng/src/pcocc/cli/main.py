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
"""pcocc-ng command line entry point.

Commands are thin synchronous Click wrappers; anything touching the
asyncio-based library goes through ``asyncio.run``.
"""
import logging
import sys

import click

from .. import __version__
from ..context import Context
from ..errors import PcoccError
from . import image_cmd, template_cmd
from .ui import error


@click.group(context_settings={'help_option_names': ['-h', '--help']})
@click.option('-v', '--verbose', count=True)
@click.version_option(version=__version__)
@click.pass_context
def cli(ctx: click.Context, verbose: int) -> None:
    if verbose == 0:
        logging.basicConfig(level=logging.WARNING)
    elif verbose == 1:
        logging.basicConfig(level=logging.INFO)
    else:
        logging.basicConfig(level=logging.DEBUG)

    context = Context()
    context.verbose = verbose
    ctx.obj = context


cli.add_command(template_cmd.template)
cli.add_command(image_cmd.image)


def main() -> None:
    try:
        cli.main(standalone_mode=False)
    except PcoccError as err:
        error(str(err))
        sys.exit(-1)
    except click.ClickException as err:
        err.show()
        sys.exit(err.exit_code)
    except click.exceptions.Abort:
        sys.exit(1)


if __name__ == '__main__':
    main()
