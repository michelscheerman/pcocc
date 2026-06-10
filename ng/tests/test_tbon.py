"""Tests of the TBON tree overlay with real mTLS gRPC connections.

A 5-node tree of width 2 runs in-process on localhost; commands sent to
the root must be relayed down (and up) the tree to their destination.
"""
import asyncio

import pytest

from pcocc.agent.certs import UserCA
from pcocc.agent.proto import agent_pb2
from pcocc.agent.tbon import TreeClient, TreeNode, children_ids, parent_id, subtree_routes
from pcocc.batch.base import BatchManager
from pcocc.errors import AgentCommandError
from pcocc.kvstore.memory import MemoryKeyStore

TREE_SIZE = 5
WIDTH = 2


def test_tree_topology():
    assert parent_id(0, WIDTH) == -1
    assert [parent_id(n, WIDTH) for n in range(1, 5)] == [0, 0, 1, 1]

    assert children_ids(0, TREE_SIZE, WIDTH) == [1, 2]
    assert children_ids(1, TREE_SIZE, WIDTH) == [3, 4]
    assert children_ids(2, TREE_SIZE, WIDTH) == []

    # The root routes 3 and 4 through child 1
    assert subtree_routes(0, TREE_SIZE, WIDTH) == {1: 1, 2: 2, 3: 1, 4: 1}
    assert subtree_routes(1, TREE_SIZE, WIDTH) == {3: 3, 4: 4}

    # Legacy default width
    assert parent_id(17, 16) == 1
    assert children_ids(0, 100, 16) == list(range(1, 17))


class FakeBatch(BatchManager):
    def __init__(self, kvstore):
        super().__init__(kvstore, 'alice')
        self.batchid = 100

    def vm_count(self):
        return TREE_SIZE


async def make_handler(name, args, vmid):
    if name == 'agent-fail':
        return agent_pb2.GenericError(
            kind=agent_pb2.GenericError.AgentError,
            description='You must FAIL!')
    if name == 'crash':
        raise RuntimeError('handler crashed')
    return agent_pb2.HostnameResult(hostname=f'vm{vmid}')


@pytest.fixture
async def tree():
    kvstore = MemoryKeyStore()
    ca = UserCA.new()
    cert = ca.gen_cert('localhost')

    nodes = []
    for vmid in range(TREE_SIZE):
        node = TreeNode(vmid, FakeBatch(kvstore), make_handler, cert,
                        tree_width=WIDTH, hostname='localhost')
        await node.start()
        nodes.append(node)

    # Relay connections are established once every node is published
    await asyncio.gather(*[node.connect() for node in nodes])

    client = TreeClient(FakeBatch(kvstore), cert)
    await client.connect(vmid=0)

    yield client

    await client.close()
    for node in nodes:
        await node.stop()


async def test_route_to_every_vm(tree):
    # Commands reach direct children and grandchildren alike
    for dest in range(TREE_SIZE):
        result = await tree.command(dest, 'hostname',
                                    agent_pb2.HostnameMessage(),
                                    timeout=10)
        assert isinstance(result, agent_pb2.HostnameResult)
        assert result.hostname == f'vm{dest}'


async def test_agent_error_is_raised(tree):
    with pytest.raises(AgentCommandError, match='You must FAIL!'):
        await tree.command(4, 'agent-fail',
                           agent_pb2.HostnameMessage(), timeout=10)


async def test_handler_exception_is_agent_error(tree):
    with pytest.raises(AgentCommandError, match='handler crashed'):
        await tree.command(3, 'crash', agent_pb2.HostnameMessage(),
                           timeout=10)
