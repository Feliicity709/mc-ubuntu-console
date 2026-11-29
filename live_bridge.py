"""Private per-launch channel between the Ubuntu agent and the JVM."""
import base64
import json
import os
from pathlib import Path
import re
import secrets
import socket
import tempfile
from contextlib import contextmanager

from storage import PanelError


class LiveBridge:
    def __init__(self):
        self.directory = tempfile.TemporaryDirectory(prefix='mc-console-')
        self.port_file = Path(self.directory.name) / 'port'
        self.secret = secrets.token_urlsafe(32)

    def environment(self):
        env = os.environ.copy()
        jar = Path(__file__).resolve().with_name('live-agent.jar')
        option = f'"-javaagent:{jar}"'
        env['JAVA_TOOL_OPTIONS'] = (env.get('JAVA_TOOL_OPTIONS', '') + ' ' + option).strip()
        env.update(MC_CONSOLE_BRIDGE=str(self.port_file), MC_CONSOLE_SECRET=self.secret)
        return env

    def close(self):
        self.directory.cleanup()

    @contextmanager
    def open(self, line):
        try:
            port = int(self.port_file.read_text('ascii'))
            sock = socket.create_connection(('127.0.0.1', port), timeout=4)
        except (ValueError, OSError):
            raise PanelError('实时组件尚未就绪。请核对代理版本、重启游戏实例，并检查服务端核心是否受支持。', 409) from None
        with sock, sock.makefile('rb') as stream:
            sock.sendall((self.secret + '\n' + line + '\n').encode())
            yield stream

    def complete(self, body):
        line, cursor = body.get('text'), body.get('cursor')
        if not isinstance(line, str) or len(line) > 2000 or type(cursor) is not int or not 0 <= cursor <= len(line):
            raise PanelError('无效的指令或光标。')
        offset = int(line.startswith('/'))
        text = line[offset:]
        cursor = len(line[offset:max(offset, cursor)].encode('utf-16-le')) // 2
        with self.open('COMPLETE %d %s' % (cursor, base64.b64encode(text.encode()).decode())) as stream:
            raw = stream.readline(262145)
            if not raw:
                raise PanelError('服务端补全超时。', 503)
            result = json.loads(raw)
        if 'error' in result:
            raise PanelError(result['error'], 409)
        return {**result, 'start': result['start'] + offset, 'end': result['end'] + offset}

    def camera_line(self, query, move=False):
        def first(key, fallback):
            return query.get(key, [fallback])[0]
        dim, follow = first('dimension', 'minecraft:overworld'), first('follow', '')
        x, z, radius = int(first('x', 0)), int(first('z', 0)), int(first('radius', 3))
        if (not re.fullmatch(r'[a-z0-9_.-]+:[a-z0-9_./-]+', dim) or len(dim)>200 or
                follow != '@spawn' and not re.fullmatch(r'[A-Za-z0-9_]{0,16}', follow) or
                max(abs(x), abs(z))>1875000 or not 1 <= radius <= 6):
            raise PanelError('无效的地图视口。')
        viewer = first('viewer', '')
        if (viewer or move) and not re.fullmatch('[0-9a-f]{32}', viewer):
            raise PanelError('无效的地图订阅。')
        line = f'{"MOVE" if move else "LIVE"} {dim} {x} {z} {radius} {follow}'
        return line + (' ' + viewer if viewer else '')

    def live(self, query):
        return self.open(self.camera_line(query))

    def move(self, body):
        query = {k: [str(v)] for k,v in body.items()}
        with self.open(self.camera_line(query, move=True)) as stream:
            raw = stream.readline(100)
            if not raw or not json.loads(raw).get('ok'):
                raise PanelError('地图订阅已结束。', 409)
        return {'ok': True}
