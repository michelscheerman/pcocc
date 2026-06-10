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
"""NAT rules through nftables (replacing the legacy iptables calls).

pcocc owns a dedicated ``ip pcocc`` table so its rules never clash with
site firewall configurations. Each rule is tagged with a unique comment
so it can be deleted by handle later by an unrelated process.
"""
import json
import logging
from typing import Optional

from ..util.proc import CommandRunner
from .tracker import NetworkSetupError, Trackable

NFT_TABLE = 'pcocc'

# hook -> (chain name, priority): NAT translations happen both for
# traffic entering the host and locally-generated traffic
NAT_CHAINS = {
    'prerouting': ('prerouting', -100),
    'output': ('output', -100),
}


async def setup_nat_table(runner: CommandRunner) -> None:
    """Creates the pcocc nft table and its NAT chains (idempotent)."""
    await runner.run(['nft', 'add', 'table', 'ip', NFT_TABLE])
    for hook, (chain, priority) in NAT_CHAINS.items():
        await runner.run(
            ['nft', 'add', 'chain', 'ip', NFT_TABLE, chain,
             f'{{ type nat hook {hook} priority {priority} ; }}'])


async def teardown_nat_table(runner: CommandRunner) -> None:
    await runner.run(['nft', 'delete', 'table', 'ip', NFT_TABLE],
                     check=False)


class NftRule(Trackable):
    """One nftables rule in the pcocc table, identified by comment."""

    def __init__(self, runner: CommandRunner, chain: str, expr: str,
                 comment: str):
        super().__init__(runner)
        self.chain = chain
        self.expr = expr
        self.comment = comment

    def dump_args(self) -> dict:
        return {'chain': self.chain, 'expr': self.expr,
                'comment': self.comment}

    async def create(self) -> 'NftRule':
        await super().create()
        await self.runner.run(['nft', 'add', 'rule', 'ip', NFT_TABLE,
                               self.chain, *self.expr.split(),
                               'comment', f'"{self.comment}"'])
        return self

    async def _find_handle(self) -> Optional[int]:
        result = await self.runner.run(['nft', '-j', '-a', 'list',
                                        'chain', 'ip', NFT_TABLE,
                                        self.chain], check=False)
        if result.returncode != 0:
            return None

        try:
            listing = json.loads(result.stdout)
        except ValueError:
            return None

        for item in listing.get('nftables', []):
            rule = item.get('rule')
            if rule and rule.get('comment') == self.comment:
                return rule.get('handle')
        return None

    async def delete(self) -> None:
        handle = await self._find_handle()
        if handle is None:
            logging.info('nft rule %s already gone', self.comment)
            return
        await self.runner.run(['nft', 'delete', 'rule', 'ip', NFT_TABLE,
                               self.chain, 'handle', str(handle)])


def reverse_nat_rule(runner: CommandRunner, host_port: int, vm_ip: str,
                     vm_port: int, comment: str, chain: str) -> NftRule:
    """DNAT rule exposing a VM port on a host port."""
    return NftRule(runner, chain,
                   f'tcp dport {host_port} dnat to {vm_ip}:{vm_port}',
                   comment)


def masquerade_rule(runner: CommandRunner, source_network: str,
                    comment: str) -> NftRule:
    """Masquerades outbound traffic from the VM network."""
    return NftRule(runner, 'postrouting',
                   f'ip saddr {source_network} masquerade', comment)


async def setup_masquerade_chain(runner: CommandRunner) -> None:
    await runner.run(
        ['nft', 'add', 'chain', 'ip', NFT_TABLE, 'postrouting',
         '{ type nat hook postrouting priority 100 ; }'])


__all__ = [
    'NFT_TABLE',
    'NetworkSetupError',
    'NftRule',
    'masquerade_rule',
    'reverse_nat_rule',
    'setup_masquerade_chain',
    'setup_nat_table',
    'teardown_nat_table',
]
