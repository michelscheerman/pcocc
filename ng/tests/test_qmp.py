import pytest

from fake_qmp import FakeQmpServer, QmpErrorReply
from pcocc.hypervisor.qmp import QmpError, VmQmp


@pytest.fixture
async def qmp_pair(tmp_path):
    socket_path = str(tmp_path / 'monitor_socket')
    server = FakeQmpServer()
    await server.start(socket_path)

    client = VmQmp('test-vm')
    await client.connect(socket_path)

    yield server, client

    await client.disconnect()
    await server.stop()


async def test_lifecycle_commands(qmp_pair):
    server, client = qmp_pair

    await client.stop()
    await client.cont()
    await client.system_reset()
    await client.system_powerdown()

    assert [c for c, _ in server.commands] == [
        'stop', 'cont', 'system_reset', 'system_powerdown']


async def test_queries(qmp_pair):
    server, client = qmp_pair
    server.handlers['query-status'] = {'status': 'running',
                                       'running': True}
    server.handlers['query-migrate'] = {'status': 'completed'}
    server.handlers['query-block-jobs'] = [{'device': 'drive0',
                                            'offset': 10, 'len': 100}]
    server.handlers['query-cpus'] = [{'CPU': 0, 'thread_id': 1234}]

    assert await client.query_status() == 'running'
    assert (await client.query_migration())['status'] == 'completed'
    assert (await client.query_block_jobs())[0]['device'] == 'drive0'
    assert (await client.query_cpus())[0]['thread_id'] == 1234


async def test_operations_arguments(qmp_pair):
    server, client = qmp_pair

    await client.start_migration('/ckpt/memory-vm0')
    await client.drive_backup('drive0', '/ckpt/disk-vm0', 'top')
    await client.dump_guest_memory('/tmp/dump')
    await client.human_monitor_command('info status')

    commands = dict(server.commands)
    assert commands['migrate'] == {'uri': 'exec:lzop > /ckpt/memory-vm0'}
    assert commands['drive-backup'] == {'device': 'drive0',
                                        'target': '/ckpt/disk-vm0',
                                        'sync': 'top'}
    assert commands['dump-guest-memory'] == {'paging': True,
                                             'detach': True,
                                             'protocol': 'file:/tmp/dump'}
    assert commands['human-monitor-command'] == {
        'command-line': 'info status'}


async def test_error_reply(qmp_pair):
    server, client = qmp_pair
    server.handlers['query-status'] = QmpErrorReply('GenericError', 'boom')

    with pytest.raises(QmpError, match='boom'):
        await client.query_status()


async def test_connect_failure(tmp_path):
    client = VmQmp('test-vm')
    with pytest.raises(QmpError, match='connect'):
        await client.connect(str(tmp_path / 'nonexistent'))
