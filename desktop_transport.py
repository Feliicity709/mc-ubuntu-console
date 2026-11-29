import base64
from contextlib import contextmanager
import hashlib
import io
from http.client import HTTPConnection, HTTPResponse
import json
import os
import socket
import time
from pathlib import Path
from urllib.parse import urlencode

import paramiko


class RemoteError(Exception):
    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


class AgentStarting(RemoteError):
    pass


def ssh_fingerprint(key):
    digest = base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('=')
    return 'SHA256:' + digest


class TrustHost(paramiko.MissingHostKeyPolicy):
    def __init__(self, path, confirm):
        self.path = path
        self.confirm = confirm

    def missing_host_key(self, client, hostname, key):
        if not self.confirm(hostname, key.get_name(), ssh_fingerprint(key)):
            raise RemoteError('已取消 SSH 主机验证。')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        client.get_host_keys().add(hostname, key.get_name(), key)
        client.save_host_keys(str(self.path))


class ChannelReader(io.RawIOBase):
    def __init__(self, channel):
        super().__init__()
        self.channel = channel

    def readable(self):
        return True

    def readinto(self, buffer):
        data = self.channel.recv(len(buffer))
        buffer[:len(data)] = data
        return len(data)


class SSHHTTP(HTTPConnection):
    class Response(HTTPResponse):
        def __init__(self, sock, *args, **kwargs):
            super().__init__(sock, *args, **kwargs)
            self.fp.close()
            self.fp = io.BufferedReader(ChannelReader(sock))

        def _check_close(self):
            # Paramiko closes pending reads when the channel closes. The request context
            # owns the channel and releases it after the response body has been read.
            return False

    response_class = Response

    def __init__(self, transport, port):
        super().__init__('127.0.0.1', port, timeout=40)
        self.transport = transport

    def connect(self):
        try:
            if self.transport is None or not self.transport.is_active():
                raise RemoteError('SSH 连接已断开，请点击「连接 Ubuntu」重新连接。')
            self.sock = self.transport.open_channel('direct-tcpip', ('127.0.0.1', self.port),
                                                    ('127.0.0.1', 0), timeout=10)
            self.sock.settimeout(self.timeout)
        except paramiko.ChannelException as exc:
            if exc.code == 2:
                raise AgentStarting('Ubuntu 代理尚未监听。请核对代理端口，并用 systemctl --user status mc-ubuntu-console 检查服务。') from exc
            raise RemoteError('SSH 服务拒绝端口转发，请检查 AllowTcpForwarding 设置。') from exc
        except paramiko.SSHException as exc:
            raise RemoteError('无法通过 SSH 访问 Ubuntu 代理。请检查代理状态、端口和 SSH 转发设置。') from exc


class Remote:
    def __init__(self, port, ssh=None):
        self.port = port
        self.ssh = ssh
        self.session = ''
        self.token = ''

    @classmethod
    def connect(cls, host, port, user, password, key, agent_port, host_keys, confirm):
        ssh = paramiko.SSHClient()
        ssh.load_system_host_keys()
        if host_keys.is_file():
            ssh.load_host_keys(str(host_keys))
        ssh.set_missing_host_key_policy(TrustHost(host_keys, confirm))
        try:
            ssh.connect(host, port=port, username=user, password=password or None, key_filename=key or None,
                        timeout=10, banner_timeout=10, auth_timeout=20,
                        look_for_keys=not (key or password), allow_agent=not (key or password))
            ssh.get_transport().set_keepalive(20)
        except (paramiko.AuthenticationException, paramiko.BadHostKeyException, OSError, paramiko.SSHException) as exc:
            ssh.close()
            if isinstance(exc, paramiko.BadHostKeyException):
                raise RemoteError('SSH 主机指纹与已保存记录不一致，请向服务器管理员核对。') from exc
            if isinstance(exc, paramiko.AuthenticationException):
                raise RemoteError('SSH 身份验证失败，请核对用户名、密码或私钥口令。') from exc
            if isinstance(exc, socket.gaierror):
                raise RemoteError('无法解析主机名，请核对 Ubuntu 地址。') from exc
            raise RemoteError(f'SSH 连接失败，请检查主机、端口和私钥文件。{exc}') from exc
        except BaseException:
            ssh.close()
            raise
        return cls(agent_port, ssh)

    @contextmanager
    def connection(self):
        connection = SSHHTTP(self.ssh.get_transport(), self.port) if self.ssh else HTTPConnection('127.0.0.1', self.port, timeout=25)
        try:
            yield connection
        finally:
            connection.close()

    def login(self, token):
        for attempt in range(5):
            try:
                self.call('login', {'token': token})
                self.token = token
                return
            except AgentStarting:
                if attempt == 4:
                    raise
                time.sleep(.5)

    def call(self, path, payload=None, binary=False):
        try:
            return self.request(path, payload, binary)
        except RemoteError as exc:
            if exc.status != 401 or not self.token or path == 'login':
                raise
        self.request('login', {'token': self.token}, False)
        return self.request(path, payload, binary)

    def request(self, path, payload, binary):
        headers = {'Connection': 'close', 'Cookie': self.session}
        data = None
        if payload is not None:
            headers.update({'Content-Type': 'application/json', 'X-MC-Console': '1'})
            data = json.dumps(payload, ensure_ascii=False).encode('utf-8')
        with self.connection() as connection:
            connection.request('POST' if data is not None else 'GET', '/api/' + path, body=data, headers=headers)
            response = connection.getresponse()
            if cookie := response.getheader('Set-Cookie'):
                self.session = cookie.split(';', 1)[0]
            return self.result(response, binary)

    @staticmethod
    def result(response, binary=False):
        data = response.read()
        if response.status >= 400:
            try:
                message = json.loads(data).get('error')
            except (ValueError, AttributeError):
                message = None
            raise RemoteError(message or f'Ubuntu 代理返回 HTTP {response.status}。', response.status)
        return data if binary else json.loads(data)

    def upload(self, path, title, stop, progress):
        self.call('servers')
        with path.open('rb') as source, self.connection() as connection:
            total = os.fstat(source.fileno()).st_size
            if not 0 < total <= 16 * 1024 ** 3:
                raise RemoteError('请选择不超过 16 GiB 的服务端压缩包。')
            connection.putrequest('POST', '/api/servers/upload?' + urlencode({'title': title}))
            for name, value in {'Content-Type': 'application/octet-stream', 'Content-Length': str(total),
                                'X-MC-Console': '1', 'Cookie': self.session, 'Connection': 'close'}.items():
                connection.putheader(name, value)
            connection.endheaders()
            sent, last = 0, -1
            while sent < total:
                if stop.is_set():
                    raise RemoteError('已取消上传。')
                block = source.read(min(512 * 1024, total - sent))
                if not block:
                    raise RemoteError('上传期间源文件被截短。')
                try:
                    connection.send(block)
                except (OSError, EOFError):
                    return self.result(connection.getresponse())
                sent += len(block)
                current = sent * 100 // total
                if current != last:
                    progress(current)
                    last = current
            connection.sock.settimeout(1800)
            return self.result(connection.getresponse())

    def close(self):
        self.token = ''
        self.session = ''
        if self.ssh:
            self.ssh.close()
