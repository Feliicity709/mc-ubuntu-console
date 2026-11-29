from collections import deque
import io
import json
import os
import platform
from pathlib import Path
import re
import shlex
import signal
import shutil
import socket
import struct
import subprocess
import threading
import time

from live_bridge import LiveBridge
from storage import PanelError, local_file, properties


ANSI = re.compile(r'\x1b\[[0-?]*[ -/]*[@-~]')
MESSAGE = re.compile(r'(?:\[[^\]]+\]\s*)+:\s*')
START_REGION = re.compile(r'Preparing start region for dimension\s+([^\s]+)')
START_PERCENT = re.compile(r'Preparing spawn area:\s*(\d+)%')
READY = re.compile(r'Done \([\d.,]+s\)!')
CHUNKY = re.compile(r'\[Chunky\].*?[Tt]ask running for\s+(\S+?)\.?\s+Processed:\s*([\d,]+)\s+chunks?\s*\(([\d.]+)%\)', re.I)
CHUNKY_STOP = re.compile(r'\[Chunky\].*?Task (finished|paused|cancelled) for\s+(\S+?)(?:\.\s|[.:]?$)', re.I)
LIST = re.compile(r'^There are (\d+) of a max(?:imum)? (\d+) players online:\s*(.*)$')


def loader_args(root):
    matches = []
    for vendor in ('net/minecraftforge/forge', 'net/neoforged/neoforge'):
        matches.extend(p for p in (root / 'libraries' / vendor).glob('*/unix_args.txt') if p.is_file())
    return sorted(matches)


def automatic_commands(root):
    setup = 'bash setup.sh' if (root / 'setup.sh').is_file() else ''
    if not setup:
        installers = [p for p in sorted(root.glob('*-installer.jar')) if p.name.startswith(('forge-', 'neoforge-')) and p.is_file()]
        if len(installers) == 1:
            setup = f'java -jar {shlex.quote(installers[0].name)} --installServer'
    for name in ('start.sh', 'run.sh', 'server.sh'):
        if (root / name).is_file():
            return f'bash {name} nogui' if name == 'run.sh' else f'bash {name}', setup
    args = loader_args(root)
    if len(args) == 1:
        command = ['java']
        if (root / 'user_jvm_args.txt').is_file():
            command.append('@user_jvm_args.txt')
        command.extend(['@' + args[0].relative_to(root).as_posix(), 'nogui'])
        return shlex.join(command), setup
    for name in ('fabric-server-launch.jar', 'quilt-server-launch.jar', 'paper.jar', 'purpur.jar'):
        if (root / name).is_file():
            return f'java -jar {name} nogui', setup
    jars = [file for file in sorted(root.glob('*.jar')) if file.is_file() and not re.search(
        r'installer|bootstrap|sources|-api|universal', file.stem, re.I)]
    wrappers = [p for p in jars if re.match(r'^(?:paper-|purpur-|spigot-|fabric-server-mc\.|quilt-server-|forge-)', p.name, re.I)]
    if len(wrappers) == 1:
        return f'java -jar {shlex.quote(wrappers[0].name)} nogui', setup
    if not wrappers:
        for name in ('server.jar', 'minecraft_server.jar'):
            if (root / name).is_file():
                return f'java -jar {name} nogui', setup
    return (f'java -jar {shlex.quote(jars[0].name)} nogui' if len(jars) == 1 else ''), setup


def diagnostics(instance):
    root = instance.root
    command, setup = automatic_commands(root)
    configured = instance.record.get('command') or ''
    args = argv(configured) if configured else []
    profile = '自定义启动'
    evidence = ' '.join([configured, command, *(p.relative_to(root).as_posix() for p in loader_args(root))]).lower()
    for marker, name in [('neoforge', 'NeoForge'), ('minecraftforge', 'Forge'), ('forge-', 'Forge'),
                         ('fabric', 'Fabric'), ('quilt', 'Quilt'), ('purpur', 'Purpur'), ('paper', 'Paper'), ('spigot', 'Spigot')]:
        if marker in evidence:
            profile = name
            break
    else:
        if '-jar' in args:
            profile = 'Java JAR'
        elif command.startswith('bash '):
            profile = 'Linux 启动脚本'
    checks = []
    def check(name, ok, detail):
        checks.append({'name': name, 'ok': ok, 'detail': detail})

    check('实例目录', root.is_dir() and os.access(root, os.W_OK), str(root))
    check('启动入口', bool(configured), configured or '请运行安装或填写启动命令')
    if args:
        exe = args[0]
        resolved = str(root / exe) if '/' in exe or os.path.isabs(exe) else shutil.which(exe)
        check('启动程序', bool(resolved and os.access(resolved, os.X_OK)), resolved or f'找不到 {exe}')
        if '-jar' in args:
            pos = args.index('-jar') + 1
            jar = root / args[pos] if pos < len(args) else None
            check('核心 JAR', bool(jar and jar.is_file()), str(jar) if jar else '缺少 -jar 参数')
    java = shutil.which('java')
    if args and Path(args[0]).name.lower() in ('java', 'java.exe') and ('/' in args[0] or os.path.isabs(args[0])):
        java = str(root / args[0])
    version = '未在 PATH 中找到 Java，启动脚本也可指定独立运行时'
    if java:
        try:
            output = subprocess.run([java, '-version'], capture_output=True, text=True, errors='replace', timeout=5)
            version = next(iter((output.stderr or output.stdout).splitlines()), '无法读取 Java 版本')
        except (OSError, subprocess.TimeoutExpired):
            version = 'Java 版本读取失败'
    check('Java 环境', None, version)
    accepted = properties(local_file(root, 'eula.txt')).get('eula', '').lower() == 'true'
    check('Minecraft EULA', accepted, '已记录同意' if accepted else '请阅读条款并在实例设置中记录同意')
    if platform.system() == 'Linux' and Path('/run/systemd/system').is_dir():
        import pwd
        account = pwd.getpwuid(os.getuid()).pw_name
        linger = (Path('/var/lib/systemd/linger') / account).is_file()
        check('退出 SSH 后保持运行', linger, '已启用 systemd 用户驻留' if linger else f'管理员可执行 sudo loginctl enable-linger {shlex.quote(account)}')
    os_name = platform.system() + ' ' + platform.release()
    try:
        distro = properties(Path('/etc/os-release')).get('PRETTY_NAME')
        if distro:
            os_name = distro.strip('"')
    except OSError:
        pass
    return {'core': profile, 'system': os_name, 'arch': platform.machine(), 'python': platform.python_version(),
            'command': command, 'setup': setup, 'checks': checks}


def argv(command):
    try:
        args = shlex.split(command)
    except ValueError as exc:
        raise PanelError(f'启动参数格式无效：{exc}') from None
    if not args or len(command) > 2000 or any(c in command for c in '\r\n\x00'):
        raise PanelError('请填写一行有效命令。')
    return args


def varint(number):
    result = bytearray()
    while number >= 128:
        result.append((number & 127) | 128)
        number >>= 7
    return bytes(result) + bytes([number])


def read_varint(read):
    result = 0
    for shift in range(0, 35, 7):
        part = read(1)[0]
        result |= (part & 127) << shift
        if not part & 128:
            return result
    raise ValueError('Bad Minecraft packet length')


def game_status(root):
    config = properties(local_file(root, 'server.properties'))
    port = int(config.get('server-port', '25565'))
    address = config.get('server-ip', '').strip() or '127.0.0.1'
    address = {'0.0.0.0': '127.0.0.1', '::': '::1'}.get(address, address)
    name = address.encode('utf-8')
    handshake = b'\x00\xff\xff\xff\xff\x0f' + varint(len(name)) + name + struct.pack('>H', port) + b'\x01'
    with socket.create_connection((address, port), timeout=1.2) as connection:
        with connection.makefile('rb') as stream:
            def read(length):
                data = stream.read(length)
                if len(data) != length:
                    raise ValueError('Incomplete Minecraft status packet')
                return data

            connection.sendall(varint(len(handshake)) + handshake + b'\x01\x00')
            packet_size = read_varint(read)
            packet_type = read_varint(read)
            if packet_type != 0 or not 0 < packet_size <= 512 * 1024:
                raise ValueError('Bad Minecraft status packet')
            length = read_varint(read)
            if not 0 < length <= packet_size:
                raise ValueError('Bad Minecraft status JSON length')
            result = json.loads(read(length))
    players = result.get('players', {})
    return {'online': players.get('online'), 'max': players.get('max'),
            'names': [str(player['name']) for player in players.get('sample', []) if 'name' in player],
            'source': 'status', 'version': result.get('version', {}).get('name')}


class Minecraft:
    def __init__(self, record):
        self.record = record
        self.root = Path(record['path'])
        self.lock = threading.RLock()
        self.bridge = None
        self.process = None
        self.phase = 'stopped'
        self.kind = None
        self.logs = deque(maxlen=1200)
        self.sequence = 0
        self.exit_code = None
        self.started_at = None
        self.spawn = None
        self.pregen = {}
        self.rules = {}
        self.status_cache = None
        self.status_checked = 0
        self.status_pending = False
        self.list_pending = None
        self.list_cache = None

    def log(self, line, source='server'):
        line = ANSI.sub('', line).replace('\x00', '')[:4000]
        with self.lock:
            self.sequence += 1
            self.logs.append([self.sequence, time.time(), source, line])
            if source != 'server' or self.kind != 'server':
                return
            message = MESSAGE.sub('', line, count=1).strip()
            if match := START_REGION.search(message):
                self.spawn = {'dimension': match[1], 'percent': None, 'complete': False}
            if match := START_PERCENT.search(message):
                dimension = self.spawn['dimension'] if self.spawn else ''
                self.spawn = {'dimension': dimension, 'percent': min(100, int(match[1])), 'complete': False}
            if READY.match(message) and self.phase == 'starting':
                self.phase = 'running'
                if self.spawn:
                    self.spawn.update(complete=True)
            if match := CHUNKY.search(message):
                dimension = match[1].rstrip('.')
                self.pregen[dimension] = {'dimension': dimension, 'percent': min(100, float(match[3])),
                                          'chunks': int(match[2].replace(',', '')), 'state': 'active', 'updated': time.time()}
            if match := CHUNKY_STOP.search(message):
                dimension = match[2].rstrip('.:')
                task = self.pregen.setdefault(dimension, {'dimension': dimension, 'percent': None, 'chunks': None})
                task.update(state=match[1].lower(), updated=time.time())
                if match[1].lower() == 'finished':
                    task['percent'] = 100
            if match := LIST.fullmatch(message):
                pending = bool(self.list_pending and time.monotonic() - self.list_pending < 5)
                self.list_pending = None
                self.list_cache = (time.monotonic(), {'online': int(match[1]), 'max': int(match[2]),
                                   'names': [name.strip() for name in match[3].split(',') if name.strip()],
                                   'source': 'list', 'version': None})
                if pending:
                    self.logs.pop()
            if match := re.fullmatch(r'Game ?rule (\w+) is (?:currently set to|now set to):?\s*(-?\d+|true|false)', message, re.I):
                self.rules[match[1]] = match[2]

    def start(self, kind):
        with self.lock:
            if self.process is not None:
                raise PanelError('请先等当前进程结束。', 409)
            command = self.record.get('setup' if kind == 'setup' else 'command', '')
            if not command:
                raise PanelError('请先在设置页填写安装或启动命令。')
            if kind == 'server' and properties(local_file(self.root, 'eula.txt')).get('eula', '').lower() != 'true':
                raise PanelError('请先阅读并同意 Minecraft EULA。', 409)
            kwargs = {'start_new_session': True} if os.name == 'posix' else {}
            bridge = LiveBridge() if (kind == 'server' and os.name == 'posix' and
                                      Path(__file__).with_name('live-agent.jar').is_file()) else None
            if bridge:
                kwargs['env'] = bridge.environment()
            try:
                process = subprocess.Popen(argv(command), cwd=self.root, stdin=subprocess.PIPE if kind == 'server' else subprocess.DEVNULL,
                                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0, **kwargs)
            except OSError as exc:
                if bridge:
                    bridge.close()
                raise PanelError(f'无法在服务器启动进程：{exc}', 409) from None
            if process.stdin and os.name == 'posix':
                os.set_blocking(process.stdin.fileno(), False)
            self.bridge = bridge
            self.process = process
            self.phase = 'installing' if kind == 'setup' else 'starting'
            self.kind = kind
            self.exit_code = None
            self.started_at = time.time()
            self.spawn = self.status_cache = self.list_pending = self.list_cache = None
            self.status_checked = 0
            self.pregen.clear()
            self.rules.clear()
            self.log('开始执行安装命令。' if kind == 'setup' else '启动服务端进程。', 'panel')
            threading.Thread(target=self.consume, args=(process,), daemon=True).start()

    def consume(self, process):
        with io.BufferedReader(process.stdout) as reader:
            while data := reader.readline(65536):
                self.log(data.decode('utf-8', errors='replace').rstrip('\r\n'), 'server')
        code = process.wait()
        with self.lock:
            if process.stdin:
                process.stdin.close()
            self.phase = 'stopped' if code == 0 else 'failed'
            self.process = None
            if self.bridge:
                self.bridge.close()
                self.bridge = None
            self.exit_code = code
            self.log(f'{"安装" if self.kind == "setup" else "服务端"}进程已退出，退出码 {code}。', 'panel')

    def send(self, line, quiet=False):
        line = line.strip().removeprefix('/')
        if not line or len(line.encode()) > 2000 or any(ord(c) < 32 or ord(c) == 127 for c in line):
            raise PanelError('请输入一条 Minecraft 指令。')
        with self.lock:
            if not self.process or self.kind != 'server' or self.phase == 'stopping' or self.process.poll() is not None:
                raise PanelError('服务端当前无法接收指令。', 409)
            try:
                # Each command fits in a single PIPE_BUF write on Ubuntu.
                os.write(self.process.stdin.fileno(), line.encode() + b'\n')
            except BlockingIOError:
                raise PanelError('服务端暂时未读取指令，请稍后重试。', 409) from None
            except OSError:
                raise PanelError('服务端已关闭输入。', 409) from None
            if not quiet:
                self.log(line, 'command')

    def stop(self):
        with self.lock:
            self.send('stop')
            self.phase = 'stopping'

    def terminate(self, force=False):
        with self.lock:
            if self.process is None:
                return
            try:
                if os.name == 'posix':
                    os.killpg(self.process.pid, signal.SIGKILL if force else signal.SIGTERM)
                elif force:
                    self.process.kill()
                else:
                    self.process.terminate()
            except ProcessLookupError:
                pass

    def request_status(self):
        with self.lock:
            now = time.monotonic()
            if not self.process or self.kind != 'server' or self.phase != 'running':
                return None
            if not self.status_pending and now - self.status_checked > 5:
                self.status_pending = True
                self.status_checked = now
                threading.Thread(target=self.refresh_status, args=(self.process,), daemon=True).start()
            if self.list_cache and now - self.list_cache[0] < 12:
                row = self.list_cache[1].copy()
                if self.status_cache:
                    row['version'] = self.status_cache.get('version')
                return row
            return self.status_cache

    def refresh_status(self, process):
        try:
            result = game_status(self.root)
            config = properties(local_file(self.root, 'server.properties'))
            reported = config.get('enable-status', 'true').lower() == 'true'
        except (OSError, ValueError, TypeError, AttributeError, IndexError, struct.error, PanelError):
            result = None
            try:
                reported = properties(local_file(self.root, 'server.properties')).get('enable-status', 'true').lower() == 'true'
            except (OSError, PanelError):
                reported = True
        with self.lock:
            self.status_pending = False
            if self.process is not process or self.phase != 'running':
                return
            self.status_cache = result
            if not reported or not result or result['online'] is None or result['online'] > len(result['names']):
                try:
                    self.send('list', quiet=True)
                    self.list_pending = time.monotonic()
                except PanelError:
                    pass

    def snapshot(self, after, paginate=False):
        players = self.request_status()
        with self.lock:
            records = [row for row in self.logs if row[0] > after]
            more = paginate and len(records) > 500
            visible = records[:500] if paginate else records[-500:]
            return {'phase': self.phase, 'kind': self.kind, 'exitCode': self.exit_code,
                    'startedAt': self.started_at, 'pid': self.process.pid if self.process else None,
                    'spawn': self.spawn.copy() if self.spawn else None,
                    'pregen': [row.copy() for row in self.pregen.values()], 'players': players,
                    'rules': self.rules.copy(), 'logs': visible, 'hasMoreLogs': more,
                    'cursor': visible[-1][0] if more else self.sequence}


class Resources:
    def __init__(self):
        self.lock = threading.Lock()
        self.previous = None
        self.groups = {}
        self.at = 0
        self.cached = None

    def sample(self, path, pid):
        disk = shutil.disk_usage(path)
        with self.lock:
            now = time.monotonic()
            if now - self.at >= 1 or self.cached is None:
                self.refresh(now)
            host, groups = self.cached
            process = groups.get(pid, {})
        return {'cpu': host.get('cpu'), 'memoryUsed': host.get('used'), 'memoryTotal': host.get('total'),
                'diskUsed': disk.used, 'diskTotal': disk.total, 'processCpu': process.get('cpu'),
                'processRss': process.get('rss'), 'cores': os.cpu_count(), 'time': time.time()}

    def refresh(self, now):
        host, current, groups = {}, {}, {}
        try:
            with open('/proc/stat', encoding='utf-8') as file:
                fields = list(map(int, file.readline().split()[1:9]))
            with open('/proc/meminfo', encoding='utf-8') as file:
                memory = {line.split(':', 1)[0]: int(line.split()[1]) * 1024 for line in file}
            total, idle = sum(fields), fields[3] + fields[4]
            host.update(total=memory['MemTotal'], used=memory['MemTotal'] - memory['MemAvailable'])
            if self.previous:
                elapsed = total - self.previous[0]
                if elapsed > 0:
                    host['cpu'] = max(0, min(100, (1 - (idle - self.previous[1]) / elapsed) * 100))
            self.previous = total, idle
            page_size = os.sysconf('SC_PAGE_SIZE')
            ticks_per_sec = os.sysconf('SC_CLK_TCK')
            for proc in Path('/proc').iterdir():
                if not proc.name.isascii() or not proc.name.isdecimal():
                    continue
                try:
                    fields = (proc / 'stat').read_text(encoding='utf-8', errors='replace').rsplit(')', 1)[1].split()
                    group = int(fields[2])
                    entry = current.setdefault(group, [0, 0])
                    entry[0] += int(fields[11]) + int(fields[12])
                    entry[1] += max(0, int(fields[21])) * page_size
                except (OSError, IndexError, ValueError):
                    continue
            for group, (ticks, memory) in current.items():
                before = self.groups.get(group)
                cpu = max(0, (ticks - before[0]) / ticks_per_sec / (now - self.at) * 100) if before else None
                groups[group] = {'rss': memory, 'cpu': cpu}
        except (OSError, ValueError, KeyError):
            pass
        self.cached = host, groups
        self.groups = current
        self.at = now
