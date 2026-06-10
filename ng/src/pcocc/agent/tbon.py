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
"""Tree-based overlay network (TBON) fanning out agent commands.

One TreeNode runs alongside each VM (host side); nodes form an N-ary
tree rooted at VM 0 over mutually-authenticated gRPC connections, and
relay commands towards their destination so a client only ever talks to
one node. Endpoints are published in the per-user cluster namespace of
the key/value store.

Unicast routing (route_command) is implemented; the multicast streaming
RPC (route_stream) is deferred to the exec/IO milestone.
"""
import logging
import socket
from collections.abc import AsyncIterator, Awaitable
from typing import Callable, Optional, Union

import grpc
import grpc.aio
from google.protobuf import any_pb2
from google.protobuf import message as pb_message

from ..batch.base import BatchManager
from ..errors import AgentCommandError, AgentTransportError, PcoccError
from .certs import Cert
from .proto import agent_pb2, agent_pb2_grpc

TREE_WIDTH = 16
ENDPOINT_TIMEOUT_S = 30.0

# Handles a command locally: (name, args, source vmid) -> result message
# or GenericError
CommandHandler = Callable[
    [str, pb_message.Message, int],
    Awaitable[Union[pb_message.Message, 'agent_pb2.GenericError']]]


def parent_id(vmid: int, width: int = TREE_WIDTH) -> int:
    """Parent of a node in the tree (-1 for the root)."""
    return (vmid + width - 1) // width - 1


def children_ids(vmid: int, tree_size: int,
                 width: int = TREE_WIDTH) -> list[int]:
    """Direct children of a node in the tree."""
    return [child for child in
            (vmid * width + i + 1 for i in range(width))
            if child < tree_size]


def subtree_routes(vmid: int, tree_size: int,
                   width: int = TREE_WIDTH) -> dict[int, int]:
    """Maps each node of the subtree to the child relaying towards it."""
    routes: dict[int, int] = {}

    def recurse(current: int, route: int) -> None:
        for child in children_ids(current, tree_size, width):
            newroute = child if route == -1 else route
            routes[child] = newroute
            recurse(child, newroute)

    recurse(vmid, -1)
    return routes


def _error_result(source: int,
                  kind: 'agent_pb2.GenericError.ErrorKind.ValueType',
                  description: str) -> 'agent_pb2.RouteMessageResult':
    return agent_pb2.RouteMessageResult(
        source=source,
        error=agent_pb2.GenericError(kind=kind, description=description))


def _map_rpc_error(err: grpc.aio.AioRpcError,
                   source: int) -> 'agent_pb2.RouteMessageResult':
    if err.code() == grpc.StatusCode.DEADLINE_EXCEEDED:
        return _error_result(source, agent_pb2.GenericError.Timeout,
                             'Agent did not answer before time limit')
    if err.code() == grpc.StatusCode.CANCELLED:
        return _error_result(source, agent_pb2.GenericError.Cancelled,
                             'Route request cancelled')
    return _error_result(
        source, agent_pb2.GenericError.GenericError,
        f'Transport error while relaying command: {err.details()}')


def _unpack_args(request: 'agent_pb2.RouteMessage') -> pb_message.Message:
    type_name = request.args.TypeName().split('.')[-1]
    try:
        args = getattr(agent_pb2, type_name)()
    except AttributeError:
        raise PcoccError(
            f'unknown agent payload type {type_name}') from None
    request.args.Unpack(args)
    return args


def _endpoint_key(vmid: int) -> str:
    return f'hostagent/vms/{vmid}'


async def read_endpoint(batchmgr: BatchManager, vmid: int,
                        timeout: float = ENDPOINT_TIMEOUT_S
                        ) -> 'tuple[str, int]':
    """Reads the (host, port) endpoint of a tree node from the store."""
    data = await batchmgr.read_key('cluster/user', _endpoint_key(vmid),
                                   blocking=True, timeout=timeout)
    assert data is not None
    _, host, port = data.split(':')
    return host, int(port)


def _channel_credentials(cert: Cert) -> grpc.ChannelCredentials:
    return grpc.ssl_channel_credentials(
        root_certificates=cert.ca_cert,
        private_key=cert.key,
        certificate_chain=cert.cert)


class TreeNode(agent_pb2_grpc.pcoccNodeServicer):
    """Services RPC requests for one VM and relays the others."""

    def __init__(self, vmid: int, batchmgr: BatchManager,
                 handler: CommandHandler, cert: Cert,
                 tree_width: int = TREE_WIDTH,
                 hostname: Optional[str] = None):
        self.vmid = int(vmid)
        self.batchmgr = batchmgr
        self.handler = handler
        self.cert = cert
        self.tree_width = tree_width
        self.hostname = hostname or socket.gethostname()

        self.port = 0
        self._server: Optional[grpc.aio.Server] = None
        self._routes: dict[int, int] = {}
        self._parent_stub: Optional[agent_pb2_grpc.pcoccNodeStub] = None
        self._stubs: dict[int, agent_pb2_grpc.pcoccNodeStub] = {}
        self._channels: list[grpc.aio.Channel] = []

    async def start(self) -> None:
        """Starts the server and publishes the node endpoint."""
        self._server = grpc.aio.server()
        agent_pb2_grpc.add_pcoccNodeServicer_to_server(self,
                                                       self._server)

        credentials = grpc.ssl_server_credentials(
            ((self.cert.key, self.cert.cert),),
            root_certificates=self.cert.ca_cert,
            require_client_auth=True)
        self.port = self._server.add_secure_port('[::]:0', credentials)
        await self._server.start()

        logging.debug('Tree node %d listening on port %d', self.vmid,
                      self.port)
        await self.batchmgr.write_key(
            'cluster/user', _endpoint_key(self.vmid),
            f'{self.vmid}:{self.hostname}:{self.port}')

    async def connect(self) -> None:
        """Connects to the adjacent tree nodes for relaying."""
        tree_size = self.batchmgr.vm_count()
        self._routes = subtree_routes(self.vmid, tree_size,
                                      self.tree_width)
        credentials = _channel_credentials(self.cert)

        parent = parent_id(self.vmid, self.tree_width)
        if parent >= 0:
            host, port = await read_endpoint(self.batchmgr, parent)
            channel = grpc.aio.secure_channel(f'{host}:{port}',
                                              credentials)
            self._channels.append(channel)
            self._parent_stub = agent_pb2_grpc.pcoccNodeStub(channel)

        for child in children_ids(self.vmid, tree_size, self.tree_width):
            host, port = await read_endpoint(self.batchmgr, child)
            channel = grpc.aio.secure_channel(f'{host}:{port}',
                                              credentials)
            self._channels.append(channel)
            self._stubs[child] = agent_pb2_grpc.pcoccNodeStub(channel)

    async def stop(self) -> None:
        for channel in self._channels:
            await channel.close()
        if self._server is not None:
            await self._server.stop(None)

    # -- servicer ---------------------------------------------------------

    async def route_command(self, request: 'agent_pb2.RouteMessage',
                            context: grpc.aio.ServicerContext
                            ) -> 'agent_pb2.RouteMessageResult':
        if request.destination == self.vmid:
            return await self._handle_local(request)
        return await self._relay(request, context)

    async def route_stream(
            self, request_iterator: object,
            context: grpc.aio.ServicerContext
    ) -> 'AsyncIterator[agent_pb2.RouteMessageResult]':
        # Multicast streaming comes with the exec/IO milestone
        yield _error_result(self.vmid,
                            agent_pb2.GenericError.GenericError,
                            'route_stream is not implemented yet')
        await context.abort(grpc.StatusCode.UNIMPLEMENTED,
                            'route_stream is not implemented yet')

    async def _handle_local(self, request: 'agent_pb2.RouteMessage'
                            ) -> 'agent_pb2.RouteMessageResult':
        try:
            args = _unpack_args(request)
            ret = await self.handler(request.name, args, self.vmid)
        except Exception as err:
            return _error_result(self.vmid,
                                 agent_pb2.GenericError.AgentError,
                                 str(err))

        if isinstance(ret, agent_pb2.GenericError):
            return agent_pb2.RouteMessageResult(source=self.vmid,
                                                error=ret)

        result = any_pb2.Any()
        result.Pack(ret)
        return agent_pb2.RouteMessageResult(source=self.vmid,
                                            result=result)

    async def _relay(self, request: 'agent_pb2.RouteMessage',
                     context: grpc.aio.ServicerContext
                     ) -> 'agent_pb2.RouteMessageResult':
        route = self._routes.get(request.destination)
        if route is not None:
            stub = self._stubs.get(route)
            logging.debug('Routing for node %d through child %d',
                          request.destination, route)
        else:
            stub = self._parent_stub
            logging.debug('Routing for node %d through parent',
                          request.destination)

        if stub is None:
            return _error_result(
                request.destination, agent_pb2.GenericError.GenericError,
                f'No route for vm{request.destination}')

        try:
            return await stub.route_command(
                request, timeout=context.time_remaining())
        except grpc.aio.AioRpcError as err:
            return _map_rpc_error(err, request.destination)


class TreeClient:
    """Client side of the TBON: talks to one tree node."""

    def __init__(self, batchmgr: BatchManager, cert: Cert):
        self.batchmgr = batchmgr
        self.cert = cert
        self._channel: Optional[grpc.aio.Channel] = None
        self._stub: Optional[agent_pb2_grpc.pcoccNodeStub] = None

    async def connect(self, vmid: int = 0) -> None:
        host, port = await read_endpoint(self.batchmgr, vmid)
        self._channel = grpc.aio.secure_channel(
            f'{host}:{port}', _channel_credentials(self.cert))
        self._stub = agent_pb2_grpc.pcoccNodeStub(self._channel)

    async def close(self) -> None:
        if self._channel is not None:
            await self._channel.close()

    async def command(self, destination: int, name: str,
                      args: pb_message.Message,
                      timeout: Optional[float] = None
                      ) -> pb_message.Message:
        """Routes a command to a VM and returns its unpacked result."""
        assert self._stub is not None, 'client is not connected'

        packed = any_pb2.Any()
        packed.Pack(args)
        request = agent_pb2.RouteMessage(destination=destination,
                                         name=name, args=packed)

        try:
            result = await self._stub.route_command(request,
                                                    timeout=timeout)
        except grpc.aio.AioRpcError as err:
            result = _map_rpc_error(err, destination)

        if result.HasField('error'):
            if result.error.kind == agent_pb2.GenericError.AgentError:
                raise AgentCommandError(name, result.error.description,
                                        result.error.details)
            raise AgentTransportError(
                agent_pb2.GenericError.ErrorKind.Name(result.error.kind),
                result.error.description)

        type_name = result.result.TypeName().split('.')[-1]
        ret = getattr(agent_pb2, type_name)()
        result.result.Unpack(ret)
        return ret
