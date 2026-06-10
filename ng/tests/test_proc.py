import pytest

from pcocc.errors import CommandError
from pcocc.util.proc import FakeRunner, SubprocessRunner


async def test_subprocess_runner():
    runner = SubprocessRunner()
    result = await runner.run(['echo', 'hello'])
    assert result.returncode == 0
    assert result.stdout == 'hello\n'


async def test_subprocess_runner_input():
    runner = SubprocessRunner()
    result = await runner.run(['cat'], input_data='stdin data')
    assert result.stdout == 'stdin data'


async def test_subprocess_runner_failure():
    runner = SubprocessRunner()
    with pytest.raises(CommandError) as err:
        await runner.run(['sh', '-c', 'echo oops >&2; exit 3'])
    assert err.value.returncode == 3
    assert 'oops' in err.value.stderr

    result = await runner.run(['sh', '-c', 'exit 3'], check=False)
    assert result.returncode == 3


async def test_fake_runner_records_and_replays():
    runner = FakeRunner()
    runner.respond(['qemu-img', 'info'], stdout='{"format": "qcow2"}')
    runner.respond(['qemu-img'], returncode=1, stderr='generic failure')

    # Longest matching prefix wins
    result = await runner.run(['qemu-img', 'info', '--output=json', '/img'])
    assert result.stdout == '{"format": "qcow2"}'

    with pytest.raises(CommandError):
        await runner.run(['qemu-img', 'convert', 'a', 'b'])

    # Unregistered commands succeed with empty output
    result = await runner.run(['ovs-vsctl', 'show'])
    assert result.returncode == 0

    assert runner.calls == [
        ['qemu-img', 'info', '--output=json', '/img'],
        ['qemu-img', 'convert', 'a', 'b'],
        ['ovs-vsctl', 'show'],
    ]


async def test_fake_runner_callable_response():
    runner = FakeRunner()
    runner.respond_with(['touch'], lambda argv: (0, f'made {argv[1]}', ''))

    result = await runner.run(['touch', '/somewhere'])
    assert result.stdout == 'made /somewhere'
