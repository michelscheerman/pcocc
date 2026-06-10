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
"""Host-side transport to the in-VM agent over its virtio-serial port.

The wire protocol is shared with the Go guest agent and must not
change: newline-delimited base64-encoded ``AgentMessage`` protobufs.
Requests carry a correlation tag echoed by the matching reply; the
agent may also emit async messages outside of any request.
"""
import asyncio
import base64
import binascii
import logging
from typing import Optional

from google.protobuf import any_pb2
from google.protobuf import message as pb_message

from ..errors import AgentTransportError
from .proto import agent_pb2


def encode_message(msg: 'agent_pb2.AgentMessage') -> bytes:
    """Encodes an AgentMessage in the serial wire format."""
    return base64.b64encode(msg.SerializeToString()) + b'\n'


def decode_message(line: bytes) -> 'agent_pb2.AgentMessage':
    """Decodes one serial line into an AgentMessage."""
    msg = agent_pb2.AgentMessage()
    try:
        msg.ParseFromString(base64.b64decode(line.strip()))
    except (binascii.Error, pb_message.DecodeError) as err:
        raise AgentTransportError(
            'PayloadError',
            'invalid agent message: ' + str(err)) from None
    return msg


def pack_request(name: str, data: pb_message.Message,
                 tag: int) -> 'agent_pb2.AgentMessage':
    args = any_pb2.Any()
    args.Pack(data)
    return agent_pb2.AgentMessage(
        kind=agent_pb2.AgentMessage.Request,
        name=name, tag=tag, data=args)


def unpack_data(msg: 'agent_pb2.AgentMessage') -> pb_message.Message:
    """Unpacks the Any payload into its concrete agent_pb2 message."""
    type_name = msg.data.TypeName().split('.')[-1]
    try:
        result = getattr(agent_pb2, type_name)()
    except AttributeError:
        raise AgentTransportError(
            'PayloadError',
            f'unknown agent payload type {type_name}') from None
    msg.data.Unpack(result)
    return result


class SerialAgentChannel:
    """Request/reply channel to one VM agent over asyncio streams."""

    def __init__(self, reader: asyncio.StreamReader,
                 writer: asyncio.StreamWriter):
        self.reader = reader
        self.writer = writer

        self._next_tag = 1
        self._pending: dict[int, asyncio.Future[agent_pb2.AgentMessage]] = {}
        self.async_messages: asyncio.Queue[agent_pb2.AgentMessage] = \
            asyncio.Queue()
        self._reader_task: Optional[asyncio.Task[None]] = None

    @classmethod
    async def connect(cls, socket_path: str) -> 'SerialAgentChannel':
        """Connects to the qemu serial port socket of a VM."""
        try:
            reader, writer = await asyncio.open_unix_connection(socket_path)
        except OSError as err:
            raise AgentTransportError(
                'Unreachable',
                'could not connect to agent serial port: '
                + str(err)) from None

        channel = cls(reader, writer)
        channel.start()
        # Signal our presence to the guest agent
        writer.write(b'\n')
        await writer.drain()
        return channel

    def start(self) -> None:
        self._reader_task = asyncio.ensure_future(self._read_loop())

    async def close(self) -> None:
        if self._reader_task is not None:
            self._reader_task.cancel()
        self.writer.close()

        for future in self._pending.values():
            if not future.done():
                future.set_exception(AgentTransportError(
                    'Unreachable', 'agent channel closed'))
        self._pending.clear()

    async def _read_loop(self) -> None:
        try:
            while True:
                line = await self.reader.readline()
                if not line:
                    break
                if not line.strip():
                    continue
                self._dispatch(decode_message(line))
        except asyncio.CancelledError:
            raise
        except Exception as err:
            logging.debug('agent channel reader stopped: %s', err)

        for future in self._pending.values():
            if not future.done():
                future.set_exception(AgentTransportError(
                    'Unreachable', 'agent connection lost'))
        self._pending.clear()

    def _dispatch(self, msg: 'agent_pb2.AgentMessage') -> None:
        if msg.kind in (agent_pb2.AgentMessage.Reply,
                        agent_pb2.AgentMessage.Error):
            future = self._pending.pop(msg.tag, None)
            if future is not None and not future.done():
                future.set_result(msg)
            else:
                logging.warning('unexpected agent reply with tag %d',
                                msg.tag)
        else:
            self.async_messages.put_nowait(msg)

    async def send_message(self, msg: 'agent_pb2.AgentMessage') -> None:
        self.writer.write(encode_message(msg))
        await self.writer.drain()

    async def request(self, name: str, data: pb_message.Message,
                      timeout: Optional[float] = None
                      ) -> pb_message.Message:
        """Sends a request and waits for the matching reply."""
        tag = self._next_tag
        self._next_tag += 1

        loop = asyncio.get_event_loop()
        future: asyncio.Future[agent_pb2.AgentMessage] = \
            loop.create_future()
        self._pending[tag] = future

        await self.send_message(pack_request(name, data, tag))

        try:
            reply = await asyncio.wait_for(future, timeout)
        except asyncio.TimeoutError:
            self._pending.pop(tag, None)
            raise AgentTransportError(
                'Timeout',
                f'agent did not answer {name} in time') from None

        if reply.kind == agent_pb2.AgentMessage.Error:
            error = unpack_data(reply)
            description = getattr(error, 'description',
                                  'agent returned an error')
            raise AgentTransportError('AgentError', str(description))

        return unpack_data(reply)
