"""Tests of the host-to-guest serial transport.

A fake guest agent speaks the wire protocol (newline-delimited base64
protobufs) over a unix socket, standing in for the Go agent behind the
virtio-serial port.
"""
import asyncio
import base64

import pytest
from google.protobuf import any_pb2

from pcocc.agent.proto import agent_pb2
from pcocc.agent.transport import SerialAgentChannel, decode_message, encode_message, pack_request
from pcocc.errors import AgentTransportError


def test_wire_format_roundtrip():
    msg = pack_request('hostname', agent_pb2.HelloMessage(), tag=7)

    wire = encode_message(msg)
    # Newline-delimited base64: what the Go agent reads line by line
    assert wire.endswith(b'\n')
    assert base64.b64decode(wire.strip()) == msg.SerializeToString()

    decoded = decode_message(wire)
    assert decoded.kind == agent_pb2.AgentMessage.Request
    assert decoded.name == 'hostname'
    assert decoded.tag == 7


def test_decode_garbage():
    with pytest.raises(AgentTransportError, match='invalid agent message'):
        decode_message(b'!!!not-base64!!!\n')


class FakeGuestAgent:
    """Replies to requests like the in-VM Go agent."""

    def __init__(self):
        self.received = []
        self.server = None

    async def start(self, path):
        self.server = await asyncio.start_unix_server(self._handle, path)

    async def stop(self):
        self.server.close()
        await self.server.wait_closed()

    async def _handle(self, reader, writer):
        while True:
            line = await reader.readline()
            if not line:
                break
            if not line.strip():
                continue  # presence ping from the host

            msg = decode_message(line)
            self.received.append(msg)

            if msg.name == 'fail':
                error = agent_pb2.GenericError(
                    kind=agent_pb2.GenericError.AgentError,
                    description='You must FAIL!')
                data = any_pb2.Any()
                data.Pack(error)
                reply = agent_pb2.AgentMessage(
                    kind=agent_pb2.AgentMessage.Error,
                    tag=msg.tag, data=data)
            elif msg.name == 'silent':
                continue
            else:
                result = agent_pb2.HelloResult(epoch=123, version=2)
                data = any_pb2.Any()
                data.Pack(result)
                reply = agent_pb2.AgentMessage(
                    kind=agent_pb2.AgentMessage.Reply,
                    tag=msg.tag, data=data)

            writer.write(encode_message(reply))
            await writer.drain()


@pytest.fixture
async def channel(tmp_path):
    agent = FakeGuestAgent()
    socket_path = str(tmp_path / 'serial_pcocc_agent_socket')
    await agent.start(socket_path)

    chan = await SerialAgentChannel.connect(socket_path)
    yield agent, chan

    await chan.close()
    await agent.stop()


async def test_request_reply(channel):
    agent, chan = channel

    result = await chan.request('hello', agent_pb2.HelloMessage(),
                                timeout=5)
    assert isinstance(result, agent_pb2.HelloResult)
    assert result.epoch == 123

    assert agent.received[0].kind == agent_pb2.AgentMessage.Request
    assert agent.received[0].name == 'hello'


async def test_concurrent_requests_correlated_by_tag(channel):
    _, chan = channel

    results = await asyncio.gather(
        chan.request('hello', agent_pb2.HelloMessage(), timeout=5),
        chan.request('hello', agent_pb2.HelloMessage(), timeout=5),
        chan.request('hello', agent_pb2.HelloMessage(), timeout=5))
    assert all(isinstance(r, agent_pb2.HelloResult) for r in results)


async def test_agent_error(channel):
    _, chan = channel

    with pytest.raises(AgentTransportError, match='You must FAIL!'):
        await chan.request('fail', agent_pb2.HelloMessage(), timeout=5)


async def test_request_timeout(channel):
    _, chan = channel

    with pytest.raises(AgentTransportError, match='did not answer'):
        await chan.request('silent', agent_pb2.HelloMessage(),
                           timeout=0.1)


async def test_connect_failure(tmp_path):
    with pytest.raises(AgentTransportError, match='could not connect'):
        await SerialAgentChannel.connect(str(tmp_path / 'missing'))
