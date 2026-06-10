"""In-process fake QMP server speaking the QMP wire protocol on a unix
socket, used to test the qmp client and the machine launch path."""
import asyncio
import json


class QmpErrorReply:
    def __init__(self, err_class='GenericError', desc='fake error'):
        self.err_class = err_class
        self.desc = desc


class FakeQmpServer:
    def __init__(self, handlers=None):
        self.handlers = handlers or {}
        self.commands = []
        self.server = None

    async def start(self, path):
        self.server = await asyncio.start_unix_server(self._handle, path)

    async def stop(self):
        if self.server is not None:
            self.server.close()
            await self.server.wait_closed()

    async def _handle(self, reader, writer):
        greeting = {'QMP': {'version': {'qemu': {'major': 5, 'minor': 2,
                                                 'micro': 0},
                                        'package': 'fake'},
                            'capabilities': []}}
        writer.write(json.dumps(greeting).encode() + b'\n')
        await writer.drain()

        decoder = json.JSONDecoder()
        buf = ''
        while True:
            data = await reader.read(4096)
            if not data:
                break
            buf += data.decode()
            while buf.strip():
                try:
                    obj, end = decoder.raw_decode(buf.strip())
                except ValueError:
                    break
                buf = buf.strip()[end:]
                await self._dispatch(obj, writer)

    async def _dispatch(self, obj, writer):
        cmd = obj.get('execute')
        args = obj.get('arguments')
        msg_id = obj.get('id')

        if cmd != 'qmp_capabilities':
            self.commands.append((cmd, args))

        if cmd == 'qmp_capabilities':
            result = {}
        else:
            handler = self.handlers.get(cmd, {})
            result = handler(args) if callable(handler) else handler

        if isinstance(result, QmpErrorReply):
            response = {'error': {'class': result.err_class,
                                  'desc': result.desc}}
        else:
            response = {'return': result}
        if msg_id is not None:
            response['id'] = msg_id

        writer.write(json.dumps(response).encode() + b'\n')
        await writer.drain()
