import argparse
import base64
import binascii
import contextlib
import hashlib
import hmac
from http import cookies
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import logging
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import tarfile
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit
import uuid
import zipfile
import zlib

from saved_terrain import SavedTerrain
from runtime import Minecraft, Resources, argv, automatic_commands, diagnostics
from storage import (MAX_UPLOAD, PanelError, WorldScanner, backup, extract_archive, local_file,
                     png64, properties, read_json, update_properties, write_json, atomic_write)


WEB = Path(__file__).resolve().parent / 'web'
PROPERTIES = {
    'motd': (str, 'A Minecraft Server'), 'server-port': (int, 25565, 1, 65535),
    'max-players': (int, 20, 1, 10000), 'view-distance': (int, 10, 2, 32),
    'simulation-distance': (int, 10, 2, 32), 'spawn-protection': (int, 16, 0, 100000),
    'difficulty': (str, 'easy', ('peaceful', 'easy', 'normal', 'hard')),
    'gamemode': (str, 'survival', ('survival', 'creative', 'adventure', 'spectator')),
    'online-mode': (bool, True), 'white-list': (bool, False), 'pvp': (bool, True),
    'allow-flight': (bool, False), 'hardcore': (bool, False), 'enable-command-block': (bool, False),
    'enable-status': (bool, True),
}
RULES = {'keepInventory': bool, 'doDaylightCycle': bool, 'doWeatherCycle': bool,
         'doMobSpawning': bool, 'mobGriefing': bool, 'doFireTick': bool,
         'doInsomnia': bool, 'doImmediateRespawn': bool, 'randomTickSpeed': int,
         'playersSleepingPercentage': int}
STATIC = {'/': ('index.html', 'text/html; charset=utf-8'),
          '/style.css': ('style.css', 'text/css; charset=utf-8'),
          '/app.js': ('app.js', 'text/javascript; charset=utf-8')}


def required_text(payload, key, limit, optional=False):
    value = payload.get(key, '')
    if not isinstance(value, str):
        raise PanelError('文本字段格式无效。')
    value = value.strip()
    if (not value and not optional) or len(value) > limit or any(ord(c) < 32 for c in value):
        raise PanelError(f'请填写有效内容（{key}）。')
    return value


def field_values(payload):
    updates = {}
    for key, value in payload.items():
        spec = PROPERTIES.get(key)
        if not spec or type(value) is not spec[0]:
            raise PanelError(f'设置格式无效：{key}')
        if type(value) is int and not spec[2] <= value <= spec[3]:
            raise PanelError(f'{key} 范围为 {spec[2]} 至 {spec[3]}。')
        if key == 'motd' and (len(value) > 500 or '\x00' in value or '\r' in value):
            raise PanelError('MOTD 最多 500 个字符。')
        if len(spec) == 3 and value not in spec[2]:
            raise PanelError(f'无法识别的选项：{key}')
        updates[key] = str(value).lower() if type(value) is bool else str(value)
    return updates


def display_config(path):
    raw = properties(path)
    result = {}
    for key, spec in PROPERTIES.items():
        kind, fallback, *_ = spec
        value = raw.get(key)
        if value is None:
            result[key] = fallback
        elif kind is bool:
            result[key] = value.lower() == 'true'
        elif kind is int:
            try:
                result[key] = int(value)
            except ValueError:
                result[key] = fallback
        elif len(spec) == 3 and value.isascii() and value.isdecimal() and int(value) < len(spec[2]):
            result[key] = spec[2][int(value)]
        else:
            result[key] = value
    return result, raw.get('level-name', 'world') or 'world'


class Panel:
    def __init__(self, data):
        self.data = data.resolve()
        self.data.mkdir(parents=True, exist_ok=True)
        for folder in ('servers', 'uploads', 'backups'):
            (self.data / folder).mkdir(exist_ok=True)
        self.login_key = (self.data / 'token.sha256').read_text(encoding='ascii').strip()
        if not re.fullmatch('[0-9a-f]{64}', self.login_key):
            raise ValueError('Invalid token.sha256. Run init --rotate.')
        self.session_key = secrets.token_bytes(32)
        self.lock = threading.RLock()
        self.scan_lock = threading.Lock()
        self.uploads = threading.BoundedSemaphore(2)
        self.scanner = WorldScanner()
        self.saved_terrain = SavedTerrain()
        self.resources = Resources()
        self.registry = self.data / 'servers.json'
        self.servers = {row['id']: Minecraft(row) for row in read_json(self.registry, [])}
        self.shutting_down = False

    def persist(self, records):
        write_json(self.registry, records)

    def add(self, title, path, identity=None):
        with self.lock:
            if self.shutting_down:
                raise PanelError('面板正在关闭。', 503)
            for server in self.servers.values():
                if path.is_relative_to(server.root) or server.root.is_relative_to(path):
                    raise PanelError('该目录与一个已注册服务端重叠。', 409)
            command, setup = automatic_commands(path)
            record = {'id': identity or uuid.uuid4().hex, 'title': title, 'path': str(path),
                      'command': command, 'setup': setup}
            instance = Minecraft(record)
            self.persist([*(server.record for server in self.servers.values()), record])
            self.servers[record['id']] = instance
        return self.summary(instance)

    def existing(self, body):
        title = required_text(body, 'title', 100)
        path = Path(required_text(body, 'path', 2000)).expanduser()
        if not path.is_absolute():
            raise PanelError('请输入 Ubuntu 服务端的绝对目录。')
        path = path.resolve()
        if not path.is_dir() or not os.access(path, os.R_OK | os.W_OK | os.X_OK):
            raise PanelError('目录不存在，或面板账号缺少读写权限。')
        if path.is_relative_to(self.data) or self.data.is_relative_to(path):
            raise PanelError('请选择面板数据目录之外的服务端目录。')
        return self.add(title, path)

    @staticmethod
    def summary(instance):
        with instance.lock:
            return {'id': instance.record['id'], 'title': instance.record['title'], 'phase': instance.phase}

    def update(self, instance, body):
        title = required_text(body, 'title', 100)
        command = required_text(body, 'command', 2000, optional=True)
        setup = required_text(body, 'setup', 2000, optional=True)
        for value in (command, setup):
            if value:
                argv(value)
        with self.lock, instance.lock:
            record = {**instance.record, 'title': title, 'command': command, 'setup': setup}
            self.persist([record if server is instance else server.record for server in self.servers.values()])
            instance.record = record
        return self.summary(instance)

    def upload(self, input_file, amount, title):
        if amount <= 0 or amount > MAX_UPLOAD:
            raise PanelError('压缩包必须在 1 字节至 16 GiB 之间。', 413)
        if amount + 128 * 1024 ** 2 > shutil.disk_usage(self.data).free:
            raise PanelError('剩余空间不足，无法接收压缩包。', 507)
        if not self.uploads.acquire(blocking=False):
            raise PanelError('当前上传已满，请稍后重试。', 429)
        try:
            with tempfile.TemporaryDirectory(prefix='upload-', dir=self.data / 'uploads') as folder:
                folder = Path(folder)
                source = folder / 'archive'
                with source.open('wb') as file:
                    remaining = amount
                    while remaining:
                        data = input_file.read(min(remaining, 1024 ** 2))
                        if not data:
                            raise PanelError('上传中断。')
                        file.write(data)
                        remaining -= len(data)
                unpacked = folder / 'unpacked'
                unpacked.mkdir()
                try:
                    content = extract_archive(source, unpacked)
                except (tarfile.TarError, zipfile.BadZipFile, ValueError, RuntimeError, NotImplementedError, EOFError, zlib.error) as exc:
                    raise PanelError(f'无法解包。请选择有效的 ZIP、TAR、TAR.GZ 或 TGZ 文件。({exc})') from None
                identity = uuid.uuid4().hex
                output = self.data / 'servers' / identity
                content.rename(output)
                try:
                    return self.add(title, output, identity)
                except BaseException:
                    output.rename(content)
                    raise
        finally:
            self.uploads.release()

    def backups(self, instance, *names):
        directory = self.data / 'backups' / instance.record['id']
        directory.mkdir(exist_ok=True)
        backup(instance.root, directory, *names)

    def shutdown(self):
        with self.lock:
            self.shutting_down = True
            instances = list(self.servers.values())
        for instance in instances:
            with instance.lock:
                if instance.kind == 'setup':
                    instance.terminate()
                elif instance.process and instance.phase != 'stopping':
                    with contextlib.suppress(PanelError):
                        instance.stop()
        deadline = time.monotonic() + 45
        while time.monotonic() < deadline and any(instance.process for instance in instances):
            time.sleep(.2)
        for instance in instances:
            instance.terminate()
        deadline = time.monotonic() + 5
        while time.monotonic() < deadline and any(instance.process for instance in instances):
            time.sleep(.2)
        for instance in instances:
            instance.terminate(force=True)

    def cookie(self):
        value = f'{int(time.time()) + 8 * 3600}.{secrets.token_urlsafe(24)}'
        signature = hmac.digest(self.session_key, value.encode(), 'sha256').hex()
        return f'mc_console={value}.{signature}; Path=/; HttpOnly; SameSite=Strict; Max-Age=28800'

    def valid_cookie(self, header):
        try:
            jar = cookies.SimpleCookie(header or '')
            raw = jar['mc_console'].value
            expiration, _, signature = raw.split('.')
            expected = hmac.digest(self.session_key, raw.rsplit('.', 1)[0].encode(), 'sha256').hex()
            return int(expiration) >= time.time() and hmac.compare_digest(signature, expected)
        except (cookies.CookieError, KeyError, ValueError, TypeError):
            return False


class Handler(BaseHTTPRequestHandler):
    server_version = 'MinecraftConsole/1.0'
    protocol_version = 'HTTP/1.1'

    @property
    def panel(self):
        return self.server.panel

    def log_message(self, format, *args):
        if len(args) > 1 and str(args[1]).startswith('5'):
            super().log_message(format, *args)

    def respond(self, status, data=b'', content='application/json; charset=utf-8', extra=None):
        self.send_response(status)
        self.send_header('Content-Type', content)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        self.send_header('Content-Security-Policy', "default-src 'self'; img-src 'self' blob:; object-src 'none'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if self.close_connection:
            self.send_header('Connection', 'close')
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if data:
            self.wfile.write(data)

    def json(self, data, status=200, extra=None):
        self.respond(status, json.dumps(data, ensure_ascii=False, allow_nan=False).encode(), extra=extra)

    def length(self):
        if self.headers.get('Transfer-Encoding') or len(self.headers.get_all('Content-Length', [])) != 1:
            raise PanelError('请求需要有效的 Content-Length。', 411)
        try:
            size = int(self.headers['Content-Length'])
        except ValueError:
            raise PanelError('请求长度无效。') from None
        if size < 0:
            raise PanelError('请求长度无效。')
        return size

    def body(self):
        if self.headers.get_content_type() != 'application/json':
            raise PanelError('请求格式必须是 JSON。', 415)
        size = self.length()
        if size > 512 * 1024:
            raise PanelError('请求过大。', 413)
        value = json.loads(self.rfile.read(size))
        if not isinstance(value, dict):
            raise PanelError('请求内容必须是 JSON 对象。')
        return value

    def do_GET(self):
        self.handle_request(False)

    def do_POST(self):
        self.handle_request(True)

    def handle_request(self, post):
        self.connection.settimeout(45)
        try:
            host = self.headers.get('Host', '')
            if not re.fullmatch(r'(?:127\.0\.0\.1|localhost|\[::1\])(?::\d{1,5})?', host, re.I):
                raise PanelError('请通过本机地址或 SSH 隧道访问面板。', 403)
            path = urlsplit(self.path)
            if not post and path.path in STATIC:
                if self.server.agent_only:
                    raise PanelError('请使用方块控制台桌面客户端。', 404)
                name, content = STATIC[path.path]
                file = WEB / name
                if not file.is_file():
                    raise PanelError('请使用方块控制台桌面客户端。', 404)
                return self.respond(200, file.read_bytes(), content)
            if post and (self.headers.get('X-MC-Console') != '1' or
                         self.headers.get('Origin', f'http://{host}') != f'http://{host}'):
                raise PanelError('请求来源无效。', 403)
            if post and path.path == '/api/login':
                key = required_text(self.body(), 'token', 200)
                if not hmac.compare_digest(hashlib.sha256(key.encode()).hexdigest(), self.panel.login_key):
                    time.sleep(.25)
                    raise PanelError('访问密钥不正确。', 401)
                return self.json({'ok': True}, extra={'Set-Cookie': self.panel.cookie()})
            if not self.panel.valid_cookie(self.headers.get('Cookie')):
                raise PanelError('请登录面板。', 401)
            if post and self.panel.shutting_down:
                raise PanelError('面板正在关闭。', 503)
            return self.route(path.path, parse_qs(path.query), post)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            self.close_connection = True
        except PanelError as exc:
            self.close_connection = True
            return self.json({'error': str(exc)}, exc.status)
        except (ValueError, UnicodeError, binascii.Error):
            self.close_connection = True
            return self.json({'error': '请求或文件格式无效。'}, 400)
        except OSError as exc:
            self.close_connection = True
            return self.json({'error': f'服务器文件或进程操作失败：{exc}'}, 409)
        except Exception:
            self.close_connection = True
            logging.exception('处理面板请求失败')
            return self.json({'error': '面板内部错误，请查看面板服务日志。'}, 500)

    def route(self, path, query, post):
        if path == '/api/logout' and post:
            self.body()
            return self.json({'ok': True}, extra={'Set-Cookie': 'mc_console=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'})
        if path == '/api/servers' and not post:
            with self.panel.lock:
                return self.json({'servers': [self.panel.summary(server) for server in self.panel.servers.values()]})
        if path == '/api/servers/adopt' and post:
            return self.json(self.panel.existing(self.body()), 201)
        if path == '/api/servers/upload' and post:
            if self.headers.get_content_type() != 'application/octet-stream':
                raise PanelError('请选择服务端压缩包。', 415)
            title = required_text({'title': query.get('title', [''])[0]}, 'title', 100)
            return self.json(self.panel.upload(self.rfile, self.length(), title), 201)
        route = re.fullmatch(r'/api/servers/([a-f0-9]{32})/([a-z-]+)', path)
        if not route or route[1] not in self.panel.servers:
            raise PanelError('该页面或服务器不存在。', 404)
        instance = self.panel.servers[route[1]]
        action = route[2]
        if action == 'terrain' and post:
            _, name = display_config(local_file(instance.root, 'server.properties'))
            return self.json(self.panel.saved_terrain.query(instance.root,name,self.body()))
        if action in ('live', 'viewport', 'complete'):
            bridge = instance.bridge
            if not bridge or instance.phase != 'running':
                raise PanelError('请启动已安装实时组件的服务端。', 409)
            if action == 'viewport' and post:
                return self.json(bridge.move(self.body()))
            if action == 'complete' and post:
                return self.json(bridge.complete(self.body()))
            if action == 'live' and not post:
                with bridge.live(query) as stream:
                    first = stream.readline(1024 * 1024)
                    if not first:
                        raise PanelError('实时组件没有返回数据。', 503)
                    initial = json.loads(first)
                    if 'error' in initial:
                        raise PanelError(initial['error'], 409)
                    self.close_connection = True
                    self.send_response(200)
                    self.send_header('Content-Type', 'application/x-ndjson')
                    self.send_header('Transfer-Encoding', 'chunked')
                    self.send_header('X-MC-Viewport', '1')
                    self.send_header('Cache-Control', 'no-store')
                    self.send_header('Connection', 'close')
                    self.end_headers()
                    try:
                        row = first
                        while row:
                            self.wfile.write(b'%x\r\n' % len(row) + row + b'\r\n')
                            row = stream.readline(1024 * 1024)
                        self.wfile.write(b'0\r\n\r\n')
                    except (OSError, EOFError):
                        pass
                    return
        if post:
            return self.action(instance, action, self.body())
        return self.view(instance, action, query)

    def view(self, instance, action, query):
        root = instance.root
        if action == 'diagnostics':
            return self.json(diagnostics(instance))
        if action == 'snapshot':
            data = instance.snapshot(max(0, int(query.get('after', ['0'])[0])), query.get('pages') == ['1'])
            summary = self.panel.summary(instance)
            data.update(id=summary['id'], title=summary['title'])
            data['resources'] = self.panel.resources.sample(root if root.is_dir() else self.panel.data, data['pid'])
            return self.json(data)
        if action == 'settings':
            with instance.lock:
                config, world = display_config(local_file(root, 'server.properties'))
                icon = local_file(root, 'server-icon.png').is_file()
                eula = properties(local_file(root, 'eula.txt')).get('eula', '').lower() == 'true'
                return self.json({**instance.record, 'properties': config, 'world': world, 'icon': icon, 'eula': eula})
        if action == 'icon':
            icon = local_file(root, 'server-icon.png')
            if icon.is_file() and icon.stat().st_size <= 256 * 1024:
                return self.respond(200, png64(icon.read_bytes()), 'image/png')
        if action == 'map':
            _, world = display_config(local_file(root, 'server.properties'))
            selected = query.get('dimension', [None])[0]
            coords = (int(query['x'][0]), int(query['z'][0])) if 'x' in query and 'z' in query else None
            with self.panel.scan_lock:
                return self.json({'world': world, **self.panel.scanner.scan(root, world, selected, coords)})
        raise PanelError('该页面不存在。', 404)

    def action(self, instance, action, body):
        root = instance.root
        if action == 'profile':
            return self.json(self.panel.update(instance, body))
        with instance.lock:
            if self.panel.shutting_down:
                raise PanelError('面板正在关闭。', 503)
            if action in ('start', 'setup'):
                instance.start('server' if action == 'start' else 'setup')
            elif action == 'stop':
                instance.stop()
            elif action == 'cancel-setup':
                if instance.kind != 'setup' or instance.process is None:
                    raise PanelError('当前没有正在运行的安装任务。', 409)
                instance.terminate()
            elif action == 'command':
                instance.send(required_text(body, 'command', 2000))
            elif action in ('properties', 'icon', 'eula'):
                if instance.process:
                    raise PanelError('请先停止服务端或等待安装完成。', 409)
                if not root.is_dir():
                    raise PanelError('服务端目录不存在。', 409)
                if action == 'properties':
                    if not isinstance(body.get('values'), dict):
                        raise PanelError('缺少配置内容。')
                    updates = field_values(body['values'])
                    self.panel.backups(instance, 'server.properties')
                    update_properties(local_file(root, 'server.properties'), updates)
                elif action == 'icon':
                    icon = local_file(root, 'server-icon.png')
                    if body.get('remove') is True:
                        self.panel.backups(instance, 'server-icon.png')
                        icon.unlink(missing_ok=True)
                    else:
                        data = png64(base64.b64decode(required_text(body, 'data', 350000), validate=True))
                        self.panel.backups(instance, 'server-icon.png')
                        atomic_write(icon, data)
                elif body.get('accepted') is True:
                    self.panel.backups(instance, 'eula.txt')
                    update_properties(local_file(root, 'eula.txt'), {'eula': 'true'})
                else:
                    raise PanelError('需要明确同意 Minecraft EULA。')
            elif action == 'rule':
                rule = required_text(body, 'name', 50)
                kind = RULES.get(rule)
                value = body.get('value')
                if not kind or (value is not None and (type(value) is not kind or kind is int and not 0 <= value <= 2147483647)):
                    raise PanelError('游戏规则或规则值无效。')
                suffix = '' if value is None else ' ' + str(value).lower()
                instance.rules.pop(rule, None)
                instance.send(f'gamerule {rule}{suffix}')
            else:
                raise PanelError('该操作不存在。', 404)
        return self.json({'ok': True})


def main():
    parser = argparse.ArgumentParser(description='Minecraft Java 版 Ubuntu 管理面板')
    parser.add_argument('action', choices=('init', 'serve'))
    parser.add_argument('--data', type=Path, default=Path.home() / '.local/share/mc-ubuntu-console')
    parser.add_argument('--port', type=int, default=8765)
    parser.add_argument('--rotate', action='store_true', help='为 init 生成新密钥')
    parser.add_argument('--agent-only', action='store_true', help='只提供桌面客户端接口')
    args = parser.parse_args()
    os.umask(0o077)
    token_path = args.data / 'token.sha256'
    if args.action == 'init':
        if token_path.exists() and not args.rotate:
            print('访问密钥已配置。如需重置，请运行 init --rotate 并重启面板。')
            return
        token = secrets.token_urlsafe(32)
        atomic_write(token_path, (hashlib.sha256(token.encode()).hexdigest() + '\n').encode())
        print(f'面板访问密钥（仅显示一次）：\n{token}')
        return
    if not token_path.is_file():
        parser.error('请先使用同一个 --data 运行 init。')
    panel = Panel(args.data)
    with ThreadingHTTPServer(('127.0.0.1', args.port), Handler) as httpd:
        httpd.panel = panel
        httpd.agent_only = args.agent_only

        def stop(signum, frame):
            threading.Thread(target=httpd.shutdown, daemon=True).start()

        signal.signal(signal.SIGTERM, stop)
        signal.signal(signal.SIGINT, stop)
        print(f'面板已启动 http://127.0.0.1:{httpd.server_port}', flush=True)
        try:
            httpd.serve_forever()
        finally:
            panel.shutdown()


if __name__ == '__main__':
    main()
