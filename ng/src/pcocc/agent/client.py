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
"""Typed agent command surface over the TBON.

Maps the agent commands used by the CLI (`pcocc agent ...`, `pcocc
exec`, checkpoint orchestration) onto their protocol messages. Command
names mirror the RPC names understood by the guest agent and the
hypervisor host agent.
"""
from typing import Optional

from .proto import agent_pb2
from .tbon import TreeClient


class AgentClient:
    """High-level agent commands addressed to one VM at a time."""

    def __init__(self, tree: TreeClient,
                 timeout: Optional[float] = None):
        self._tree = tree
        self.timeout = timeout

    async def _cmd(self, vmid, name, msg, timeout=None):
        return await self._tree.command(vmid, name, msg,
                                        timeout or self.timeout)

    # -- agent liveness -----------------------------------------------------

    async def hello(self, vmid: int,
                    timeout: Optional[float] = None) -> int:
        """Pings the VM agent; returns its start epoch."""
        result = await self._cmd(vmid, 'hello',
                                 agent_pb2.HelloMessage(), timeout)
        return result.epoch

    async def hostname(self, vmid: int,
                       timeout: Optional[float] = None) -> str:
        result = await self._cmd(vmid, 'hostname',
                                 agent_pb2.HostnameMessage(), timeout)
        return result.hostname

    async def freeze(self, vmid: int,
                     timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'freeze', agent_pb2.FreezeMessage(),
                        timeout)

    async def thaw(self, vmid: int,
                   timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'thaw', agent_pb2.ThawMessage(), timeout)

    # -- process execution ----------------------------------------------------

    async def exec_start(self, vmid: int, exec_id: int, filename: str,
                         args: list[str], env: Optional[list[str]] = None,
                         username: str = '',
                         timeout: Optional[float] = None) -> None:
        """Starts a process in the guest (I/O attach comes separately)."""
        msg = agent_pb2.ExecMessage(exec_id=exec_id, filename=filename,
                                    args=args, env=env or [],
                                    username=username)
        await self._cmd(vmid, 'exec', msg, timeout)

    async def kill(self, vmid: int, exec_id: int,
                   timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'kill',
                        agent_pb2.KillMessage(exec_id=exec_id), timeout)

    async def list_execs(self, vmid: int,
                         timeout: Optional[float] = None
                         ) -> dict[int, 'agent_pb2.ExecInfo']:
        result = await self._cmd(vmid, 'listexec',
                                 agent_pb2.ListExecMessage(), timeout)
        return dict(result.execs)

    async def detach(self, vmid: int, exec_id: int, tag: int,
                     timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'detach',
                        agent_pb2.DetachMessage(exec_id=exec_id, tag=tag),
                        timeout)

    # -- guest filesystem -------------------------------------------------------

    async def mkdir(self, vmid: int, path: str, mode: int = 0o755,
                    make_parent: bool = False,
                    timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'mkdir',
                        agent_pb2.MkdirMessage(path=path, mode=mode,
                                               make_parent=make_parent),
                        timeout)

    async def chmod(self, vmid: int, path: str, mode: int,
                    recurse: bool = False,
                    timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'chmod',
                        agent_pb2.ChmodMessage(path=path, mode=mode,
                                               recurse=recurse), timeout)

    async def chown(self, vmid: int, path: str, uid: int, gid: int,
                    recurse: bool = False,
                    timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'chown',
                        agent_pb2.ChownMessage(path=path, uid=uid,
                                               gid=gid, recurse=recurse),
                        timeout)

    async def symlink(self, vmid: int, src: str, dst: str,
                      timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'ln',
                        agent_pb2.SymlinkMessage(src=src, dst=dst),
                        timeout)

    async def move(self, vmid: int, src: str, dst: str,
                   timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'mv',
                        agent_pb2.MoveMessage(src=src, dst=dst), timeout)

    async def remove(self, vmid: int, path: str, recurse: bool = False,
                     timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'rm',
                        agent_pb2.RemoveMessage(path=path,
                                                recurse=recurse), timeout)

    async def truncate(self, vmid: int, path: str, size: int,
                       timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'truncate',
                        agent_pb2.TruncateMessage(path=path, size=size),
                        timeout)

    async def stat(self, vmid: int, path: str,
                   timeout: Optional[float] = None
                   ) -> 'agent_pb2.StatResult':
        return await self._cmd(vmid, 'stat',
                               agent_pb2.StatMessage(path=path), timeout)

    async def write_file(self, vmid: int, path: str, data: bytes,
                         perms: int = 0o644, append: bool = False,
                         timeout: Optional[float] = None) -> int:
        """Writes data to a guest file, returns the bytes written."""
        result = await self._cmd(
            vmid, 'writefile',
            agent_pb2.WriteFileMessage(path=path, data=data,
                                       perms=perms, append=append),
            timeout)
        return result.written

    # -- hypervisor host agent commands ----------------------------------------

    async def dump(self, vmid: int, path: str,
                   timeout: Optional[float] = None
                   ) -> 'agent_pb2.DumpResult':
        return await self._cmd(vmid, 'dump',
                               agent_pb2.DumpMessage(path=path), timeout)

    async def checkpoint(self, vmid: int, path: str,
                         vm_suffix_path: bool = True,
                         timeout: Optional[float] = None
                         ) -> 'agent_pb2.CheckpointResult':
        return await self._cmd(
            vmid, 'checkpoint',
            agent_pb2.CheckpointMessage(path=path,
                                        vm_suffix_path=vm_suffix_path),
            timeout)

    async def save_drives(self, vmid: int, drives: list[str],
                          paths: list[str],
                          mode: 'agent_pb2.SaveDriveMessage.SaveMode.ValueType' = (
                              agent_pb2.SaveDriveMessage.TOP),
                          freeze: 'agent_pb2.SaveDriveMessage.FreezeMode.ValueType' = (
                              agent_pb2.SaveDriveMessage.TRY),
                          vm_suffix_path: bool = True,
                          stop_vm: bool = False,
                          timeout: Optional[float] = None
                          ) -> 'agent_pb2.SaveDriveResult':
        return await self._cmd(
            vmid, 'save',
            agent_pb2.SaveDriveMessage(drives=drives, paths=paths,
                                       mode=mode, freeze=freeze,
                                       vm_suffix_path=vm_suffix_path,
                                       stop_vm=stop_vm),
            timeout)

    async def monitor_cmd(self, vmid: int, cmd: list[str],
                          timeout: Optional[float] = None) -> str:
        result = await self._cmd(vmid, 'monitor_cmd',
                                 agent_pb2.MonitorCmdMessage(cmd=cmd),
                                 timeout)
        return result.output

    async def reset(self, vmid: int,
                    timeout: Optional[float] = None) -> None:
        await self._cmd(vmid, 'reset', agent_pb2.ResetMessage(), timeout)
