import json
import os
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import struct
import tarfile
import tempfile
import time
import zipfile
import zlib


class PanelError(Exception):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as file:
        temporary = Path(file.name)
        try:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        except BaseException:
            file.close()
            temporary.unlink(missing_ok=True)
            raise
    try:
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


def write_json(path, data):
    atomic_write(path, json.dumps(data, ensure_ascii=False, indent=2).encode())


def read_json(path, default):
    return json.loads(path.read_text(encoding='utf-8')) if path.is_file() else default


def local_file(root, name):
    path = root / name
    if not path.resolve().is_relative_to(root):
        raise PanelError(f'文件位于服务端目录之外：{name}')
    return path


_PROPERTY = re.compile(r'((?:\\.|[^\\\t\f =:])*)(?:[\t\f ]*[=:][\t\f ]*|[\t\f ]+)?(.*)')
_ESCAPE = re.compile(r'\\(?:u([0-9a-fA-F]{4})|(.))')


def property_decode(text):
    result = _ESCAPE.sub(lambda m: chr(int(m[1], 16)) if m[1] else {
        't': '\t', 'n': '\n', 'r': '\r', 'f': '\f',
    }.get(m[2], m[2]), text)
    return result.encode('utf-16', errors='surrogatepass').decode('utf-16', errors='replace')


def property_records(path):
    if not path.exists():
        return
    data = path.read_bytes()
    try:
        source = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        source = data.decode('latin-1')
    lines = iter(re.split(r'\r\n|[\r\n]', source.removesuffix('\n').removesuffix('\r')))
    for line in lines:
        raw = [line]
        logical = line.lstrip(' \t\f')
        if not logical or logical.startswith(('#', '!')):
            yield raw, None, None
            continue
        while (len(logical) - len(logical.rstrip('\\'))) % 2:
            logical = logical[:-1]
            following = next(lines, None)
            if following is None:
                break
            raw.append(following)
            logical += following.lstrip(' \t\f')
        match = _PROPERTY.fullmatch(logical)
        if match:
            yield raw, property_decode(match[1]), property_decode(match[2])
        else:
            yield raw, None, None


def properties(path):
    return {key: value for _, key, value in property_records(path) if key is not None}


def property_encode(value):
    encoded = []
    for char in value:
        if char in '\\\n\r\t\f ':
            encoded.append('\\' + {'\n': 'n', '\r': 'r', '\t': 't', '\f': 'f'}.get(char, char))
        elif 32 <= ord(char) <= 126:
            encoded.append(char)
        else:
            raw = char.encode('utf-16-be')
            encoded.extend('\\u' + raw[i:i+2].hex() for i in range(0, len(raw), 2))
    return ''.join(encoded)


def update_properties(path, changes):
    lines = []
    remaining = dict(changes)
    for raw, key, _ in property_records(path):
        if key not in changes:
            lines.extend(raw)
        elif key in remaining:
            lines.append(f'{key}={property_encode(remaining.pop(key))}')
    lines.extend(f'{key}={property_encode(value)}' for key, value in remaining.items())
    atomic_write(path, ('\n'.join(lines) + '\n').encode('utf-8'))


def png64(data):
    if not data.startswith(b'\x89PNG\r\n\x1a\n'):
        raise PanelError('请选择 64 × 64 的 PNG 图标。')
    offset = 8
    seen_data = False
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from('>I4s', data, offset)
        end = offset + 12 + size
        if end > len(data) or zlib.crc32(data[offset+4:end-4]) != int.from_bytes(data[end-4:end], 'big'):
            break
        if offset == 8 and (kind != b'IHDR' or size != 13 or struct.unpack_from('>II', data, 16) != (64, 64)):
            raise PanelError('服务器图标尺寸必须是 64 × 64。')
        seen_data |= kind == b'IDAT'
        if kind == b'IEND' and not size and end == len(data) and seen_data:
            return data
        offset = end
    raise PanelError('PNG 文件不完整或校验失败。')


GIB = 1024 ** 3
MAX_UPLOAD = 16 * GIB


def archive_target(destination, name):
    path = PurePosixPath(name)
    if not path.parts and name in ('', '.', './'):
        return destination
    if path.is_absolute() or any(p == '..' or '\\' in p or ':' in p or '\x00' in p for p in path.parts):
        raise PanelError('压缩包包含不受支持的路径。')
    return destination.joinpath(*path.parts)


def extract_archive(source, destination):
    if zipfile.is_zipfile(source):
        archive = zipfile.ZipFile(source)
        members = ((entry.filename, entry.file_size, entry.is_dir(),
                    stat.S_IFMT(entry.external_attr >> 16) in (0, stat.S_IFDIR, stat.S_IFREG),
                    entry.external_attr >> 16, lambda e=entry: archive.open(e)) for entry in archive.infolist())
    else:
        archive = tarfile.open(source, mode='r|*')
        members = ((entry.name, entry.size, entry.isdir(), entry.isdir() or entry.isfile(),
                    entry.mode, lambda e=entry: archive.extractfile(e)) for entry in archive)
    free = shutil.disk_usage(destination).free
    total = 0
    with archive:
        for count, (name, size, directory, ordinary, mode, open_entry) in enumerate(members, 1):
            if not ordinary:
                raise PanelError('服务端压缩包只支持普通文件和目录。')
            total += size
            if count > 500_000 or total > min(64 * GIB, max(0, free - 128 * 1024 ** 2)):
                raise PanelError('解包超过文件数量、容量上限或磁盘剩余空间。')
            target = archive_target(destination, name)
            if directory:
                target.mkdir(parents=True, exist_ok=True)
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            try:
                with open_entry() as input_file, target.open('xb') as output_file:
                    shutil.copyfileobj(input_file, output_file, 1024 * 1024)
            except FileExistsError:
                raise PanelError(f'压缩包包含重复路径：{name}') from None
            if mode & 0o111:
                target.chmod(0o700)
    while True:
        children = [child for child in destination.iterdir() if child.name not in ('__MACOSX', '.DS_Store')]
        if len(children) != 1 or not children[0].is_dir() or children[0].name in (
                'mods', 'world', 'config', 'libraries', 'plugins', 'versions'):
            break
        destination = children[0]
    if not any(destination.iterdir()):
        raise PanelError('服务端压缩包为空。')
    if any((destination / name).is_file() for name in ('modrinth.index.json', 'manifest.json')) and not any(
            path.is_file() for path in destination.glob('*.sh')) and not any(destination.glob('*.jar')):
        raise PanelError('这是启动器整合包。请上传准备好的 Java 专用服务端包。')
    return destination


def backup(root, destination, *names):
    existing = [(name, local_file(root, name)) for name in names]
    existing = [(name, path) for name, path in existing if path.is_file()]
    if not existing:
        return
    folder = Path(tempfile.mkdtemp(prefix=time.strftime('%Y%m%d-%H%M%S-'), dir=destination))
    for name, path in existing:
        shutil.copy2(path, folder / name)


REGION_NAME = re.compile(r'r\.(-?\d+)\.(-?\d+)\.mca\Z')


class WorldScanner:
    def __init__(self):
        self.cache = {}

    def scan(self, root, name, selected=None, coords=None):
        world = local_file(root, name).resolve()
        dimensions = self.dimensions(root, world, name)
        requested = next((item for item in dimensions if item[0] == selected), None)
        active = requested or (dimensions[0] if dimensions else None)
        result = {'dimensions': [{'id': key, 'label': label} for key, label, _ in dimensions],
                  'active': active[0] if active else None, 'regions': [], 'chunks': None}
        if not active:
            return result
        regions, total, unreadable, paths = [], 0, 0, set()
        for path in active[2].iterdir():
            match = REGION_NAME.fullmatch(path.name)
            if not match or path.is_symlink() or not path.is_file():
                continue
            x, z = map(int, match.groups())
            try:
                cells, count = self.header(path)
            except (ValueError, OSError):
                unreadable += 1
                continue
            paths.add(path)
            total += count
            if count:
                regions.append([x, z, count])
            if coords == (x, z):
                result['chunks'] = {'x': x, 'z': z, 'cells': [i for i in range(1024) if cells[i // 8] & (1 << (i % 8))]}
        for path in tuple(self.cache):
            if path.parent == active[2] and path not in paths:
                self.cache.pop(path, None)
        if coords is not None and result['chunks'] is None:
            result['chunks'] = {'x': coords[0], 'z': coords[1], 'cells': []}
        # Keep the region count exact and the browser payload bounded for very large maps.
        regions.sort(key=lambda entry: (max(abs(entry[0]), abs(entry[1])), entry[1], entry[0]))
        result.update(regions=regions[:12000], regionCount=len(regions), chunkCount=total,
                      unreadable=unreadable, truncated=len(regions) > 12000)
        return result

    @staticmethod
    def dimensions(root, world, name):
        worlds = []

        def add(key, label, path):
            try:
                actual = path.resolve()
            except OSError:
                return
            if actual.is_relative_to(root) and actual.is_dir() and all(item[0] != key for item in worlds):
                worlds.append((key, label, actual))

        add('minecraft:overworld', '主世界', world / 'region')
        add('minecraft:the_nether', '下界', world / 'DIM-1' / 'region')
        add('minecraft:the_nether', '下界', local_file(root, name + '_nether') / 'DIM-1' / 'region')
        add('minecraft:the_end', '末地', world / 'DIM1' / 'region')
        add('minecraft:the_end', '末地', local_file(root, name + '_the_end') / 'DIM1' / 'region')
        custom = world / 'dimensions'
        if custom.resolve().is_relative_to(root) and custom.is_dir():
            for namespace in sorted(custom.iterdir()):
                if namespace.is_symlink() or not namespace.is_dir():
                    continue
                for path in sorted(namespace.rglob('region')):
                    dimension = f'{namespace.name}:{path.parent.relative_to(namespace).as_posix()}'
                    add(dimension, dimension, path)
        if world.is_dir():
            for path in sorted(world.glob('DIM*')):
                if path.name not in ('DIM-1', 'DIM1'):
                    add(path.name, path.name, path / 'region')
        return worlds

    def header(self, path):
        meta = path.stat()
        signature = (meta.st_mtime_ns, meta.st_size, meta.st_ino)
        previous = self.cache.get(path)
        if previous and previous[0] == signature:
            return previous[1:]
        with path.open('rb') as file:
            data = file.read(4096)
        if len(data) != 4096:
            raise ValueError('Invalid Anvil location table')
        sectors = meta.st_size // 4096
        bits = bytearray(128)
        count = 0
        for index, (location,) in enumerate(struct.iter_unpack('>I', data)):
            offset, length = location >> 8, location & 255
            if 2 <= offset < sectors and length and offset + length <= sectors:
                bits[index // 8] |= 1 << (index % 8)
                count += 1
        cells = bytes(bits)
        if len(self.cache) >= 50000:
            self.cache.clear()
        self.cache[path] = (signature, cells, count)
        return cells, count
