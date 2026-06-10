"""Tests of the typed agent command surface.

A single-node tree services the commands with a validating handler:
the modern descendant of the legacy my_cluster/fail_cluster command
table from tests/conftest.py.
"""
import pytest

from pcocc.agent.certs import UserCA
from pcocc.agent.client import AgentClient
from pcocc.agent.proto import agent_pb2
from pcocc.agent.tbon import TreeClient, TreeNode
from pcocc.batch.base import BatchManager
from pcocc.errors import AgentCommandError
from pcocc.kvstore.memory import MemoryKeyStore


class FakeBatch(BatchManager):
    def __init__(self, kvstore):
        super().__init__(kvstore, 'alice')
        self.batchid = 100

    def vm_count(self):
        return 1


async def command_table(name, args, vmid):
    """Validates command payloads like the legacy my_cluster mock."""
    if name == 'hello':
        return agent_pb2.HelloResult(epoch=123)
    if name == 'hostname':
        return agent_pb2.HostnameResult(hostname='here')
    if name in ('freeze', 'thaw'):
        return agent_pb2.FreezeResult()
    if name == 'exec':
        assert args.exec_id == 1
        assert args.filename == 'ls'
        assert list(args.args) == ['-l']
        assert args.username == 'bob'
        return agent_pb2.ExecResult()
    if name == 'kill':
        assert args.exec_id == 1
        return agent_pb2.KillResult()
    if name == 'listexec':
        result = agent_pb2.ListExecResult()
        result.execs[1].filename = 'ls'
        result.execs[1].running = True
        return result
    if name == 'mkdir':
        assert args.path == '/here'
        assert args.mode == 0o777
        assert args.make_parent
        return agent_pb2.MkdirResult()
    if name == 'chown':
        assert (args.path, args.uid, args.gid) == ('/here', 123, 456)
        return agent_pb2.ChownResult()
    if name == 'ln':
        assert (args.src, args.dst) == ('/from', '/to')
        return agent_pb2.SymlinkResult()
    if name == 'mv':
        assert (args.src, args.dst) == ('/from', '/to')
        return agent_pb2.MoveResult()
    if name == 'rm':
        assert args.path == '/here' and args.recurse
        return agent_pb2.RemoveResult()
    if name == 'truncate':
        assert (args.path, args.size) == ('/here', 1234)
        return agent_pb2.TruncateResult()
    if name == 'stat':
        assert args.path == '/here'
        return agent_pb2.StatResult(name='here', size=42, is_dir=False)
    if name == 'writefile':
        assert args.path == '/here'
        assert args.data == b'test'
        assert args.append
        return agent_pb2.WriteFileResult(written=4)
    if name == 'checkpoint':
        assert args.path == '/ckpt' and args.vm_suffix_path
        return agent_pb2.CheckpointResult(status='completed')
    if name == 'save':
        assert list(args.drives) == ['drive0']
        assert list(args.paths) == ['/ckpt']
        assert args.mode == agent_pb2.SaveDriveMessage.TOP
        assert args.freeze == agent_pb2.SaveDriveMessage.TRY
        return agent_pb2.SaveDriveResult(status='completed')
    if name == 'monitor_cmd':
        assert list(args.cmd) == ['info', 'status']
        return agent_pb2.MonitorCmdResult(output='running')

    return agent_pb2.GenericError(
        kind=agent_pb2.GenericError.AgentError,
        description='Not supported')


@pytest.fixture
async def client():
    kvstore = MemoryKeyStore()
    cert = UserCA.new().gen_cert('localhost')

    node = TreeNode(0, FakeBatch(kvstore), command_table, cert,
                    hostname='localhost')
    await node.start()
    await node.connect()

    tree = TreeClient(FakeBatch(kvstore), cert)
    await tree.connect(vmid=0)

    yield AgentClient(tree, timeout=10)

    await tree.close()
    await node.stop()


async def test_liveness_commands(client):
    assert await client.hello(0) == 123
    assert await client.hostname(0) == 'here'
    await client.freeze(0)
    await client.thaw(0)


async def test_exec_commands(client):
    await client.exec_start(0, 1, 'ls', ['-l'], username='bob')
    await client.kill(0, 1)

    execs = await client.list_execs(0)
    assert execs[1].filename == 'ls'
    assert execs[1].running


async def test_file_commands(client):
    await client.mkdir(0, '/here', mode=0o777, make_parent=True)
    await client.chown(0, '/here', 123, 456)
    await client.symlink(0, '/from', '/to')
    await client.move(0, '/from', '/to')
    await client.remove(0, '/here', recurse=True)
    await client.truncate(0, '/here', 1234)

    stat = await client.stat(0, '/here')
    assert stat.size == 42 and not stat.is_dir

    assert await client.write_file(0, '/here', b'test',
                                   append=True) == 4


async def test_hypervisor_commands(client):
    ckpt = await client.checkpoint(0, '/ckpt')
    assert ckpt.status == 'completed'

    save = await client.save_drives(0, ['drive0'], ['/ckpt'])
    assert save.status == 'completed'

    assert await client.monitor_cmd(0, ['info', 'status']) == 'running'


async def test_unsupported_command(client):
    with pytest.raises(AgentCommandError, match='Not supported'):
        await client.dump(0, '/dump')
