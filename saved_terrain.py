"""Read saved Java 1.18+ Anvil surface tiles outside the game process."""
import base64
from collections import OrderedDict
from functools import lru_cache
from pathlib import Path
import io
import os
import struct
import threading
import zlib

from storage import PanelError, WorldScanner, local_file


class NBT:
    def __init__(self, data):
        self.file = io.BytesIO(data)
        self.size = len(data)
        self.budget = 200000

    def read(self, n):
        if n < 0 or n > self.size - self.file.tell():
            raise ValueError('truncated NBT')
        return self.file.read(n)

    def number(self, fmt):
        return struct.unpack(fmt, self.read(struct.calcsize(fmt)))[0]

    def string(self):
        return self.read(self.number('>H')).decode('utf-8', 'replace')

    def tag(self, kind, depth=0):
        self.budget -= 1
        if depth > 48 or self.budget < 0:
            raise ValueError('NBT limit')
        if 1 <= kind <= 6:
            return self.number(('>b','>h','>i','>q','>f','>d')[kind-1])
        if kind in (7,11,12):
            return self.read(self.number('>i') * {7:1,11:4,12:8}[kind])
        if kind == 8:
            return self.string()
        if kind == 9:
            item, count = self.number('>B'), self.number('>i')
            if not 0 <= count <= self.budget:
                raise ValueError('list length')
            return [self.tag(item, depth+1) for _ in range(count)]
        if kind == 10:
            result = {}
            while (child := self.number('>B')):
                name = self.string()
                result[name] = self.tag(child, depth+1)
            return result
        raise ValueError('NBT tag')

    def root(self):
        if self.number('>B') != 10:
            raise ValueError('invalid root')
        self.string()
        return self.tag(10)


def inflate(data, mode):
    if mode == 3:
        return data
    if mode not in (1,2):
        raise ValueError(f'不支持的区块压缩编号 {mode}')
    obj = zlib.decompressobj(31 if mode == 1 else 15)
    raw = obj.decompress(data, 8*1024*1024)
    if not obj.eof:
        raise ValueError('incomplete or oversized NBT')
    return raw


def packed(data, index, bits):
    per_long = 64 // bits
    word = struct.unpack_from('>Q', data, index // per_long * 8)[0]
    return (word >> (index % per_long * bits)) & ((1 << bits)-1)


def palette():
    rules = []
    for line in Path(__file__).with_name('terrain-colors.tsv').read_text(encoding='utf-8').splitlines():
        if line.strip() and not line.lstrip().startswith('#'):
            rgb, *tokens = line.split()
            rules.append((int(rgb,16), tokens))
    return rules


COLORS = palette()


@lru_cache(maxsize=8192)
def color(name):
    block = name.rsplit(':',1)[-1]
    for rgb,tokens in COLORS:
        if any(t=='*' or (block==t[1:] if t.startswith('=') else t in block) for t in tokens):
            return rgb
    raise ValueError('missing terrain palette fallback')


def surface(raw,x,z):
    chunk = NBT(raw).root()
    if chunk.get('xPos') != x or chunk.get('zPos') != z:
        raise ValueError('mismatched chunk')
    # Protochunks around the generated world can contain only biome/structure data.
    stage = chunk.get('Status','').split(':')[-1]
    if stage in ('empty','structure_starts','structure_references','biomes','noise'):
        return None
    sections = {s['Y']:s['block_states'] for s in chunk.get('sections',[]) if 'block_states' in s}
    heights = chunk.get('Heightmaps',{}).get('WORLD_SURFACE')
    if not heights or not sections:
        if stage in ('surface','carvers','liquid_carvers','features','initialize_light','light','spawn','heightmaps'):
            return None
        raise ValueError('缺少已生成区块的地表数据')
    bits = next((b for b in range(1,17) if ((255//(64//b))+1)*8==len(heights)),0)
    if not bits:
        raise ValueError('unsupported heightmap')
    floor = 16 * chunk['yPos']
    palettes = {y:[color(p['Name']) for p in s['palette']] for y,s in sections.items()}
    result = bytearray()
    previous = 0
    for i in range(256):
        y = floor + packed(heights,i,bits) - 1
        palette = palettes.get(y//16)
        rgb = 0x192b28
        if palette:
            data = sections[y//16].get('data',b'')
            idx = packed(data, (y%16)*256+i, max(4,(len(palette)-1).bit_length())) if len(palette)>1 else 0
            rgb = palette[idx]
        shade = .86 + max(-.10,min(.10,(y-64)*.001)) + (max(-.15,min(.13,(y-previous)*.055)) if i%16 else 0)
        previous = y
        result.extend(min(255,int(((rgb>>shift)&255)*shade+.5)) for shift in (16,8,0))
    return bytes(result)


class SavedTerrain:
    def __init__(self):
        self.cache = OrderedDict()
        self.lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(2)

    def query(self, root, name, body):
        dim = body.get('dimension')
        coords = body.get('tiles')
        if (not isinstance(dim,str) or len(dim)>200 or not isinstance(coords,list) or len(coords)>32
                or any(not isinstance(row,list) or len(row)!=3 or type(row[0])!=int or type(row[1])!=int
                       or max(abs(row[0]),abs(row[1]))>1875000 or not isinstance(row[2],str)
                       or len(row[2])>140 for row in coords)):
            raise PanelError('无效的存档地图视口。')
        if not self.slots.acquire(timeout=2):
            raise PanelError('存档地图正在读取。',503)
        try:
            world = local_file(root,name)
            dimensions = WorldScanner.dimensions(root,world,name)
            folder = next((path for key,_,path in dimensions if key==dim),None)
            result = {'dimensions':[d[0] for d in dimensions], 'tiles':[], 'missing':[], 'pending':[], 'issues':[], 'unreadable':0}
            if body.get('spawn') and world.is_dir():
                try:
                    with local_file(world,'level.dat').open('rb') as f:
                        meta = NBT(inflate(f.read(2*1024*1024),1)).root()['Data']
                        result['spawn']=[int(meta['SpawnX']),int(meta['SpawnZ'])]
                except (OSError,KeyError,ValueError,struct.error):
                    pass
            groups = {}
            for x,z,known in coords:
                groups.setdefault((x//32,z//32),[]).append((x,z,known))
            if not folder:
                result['missing']=[r[:2] for r in coords]
                return result
            for (rx,rz),rows in groups.items():
                path = folder/f'r.{rx}.{rz}.mca'
                try:
                    if path.is_symlink():raise OSError('symbolic link')
                    with path.open('rb') as f:
                        st=os.fstat(f.fileno())
                        header=f.read(8192)
                        for x,z,known in rows:
                            try:
                                i=4*((z%32)*32+x%32)
                                loc=struct.unpack_from('>I',header,i)[0]
                                if not loc:
                                    result['missing'].append([x,z])
                                    continue
                                ts=struct.unpack_from('>I',header,4096+i)[0]
                                if loc>>8<2 or not loc&255:raise ValueError('chunk location')
                                token=f'{st.st_ino:x}.{st.st_mtime_ns:x}.{ts:x}.{loc:x}'
                                if known==token:continue
                                key=(path,i)
                                with self.lock:
                                    hit=self.cache.get(key)
                                    if hit:self.cache.move_to_end(key)
                                if hit and hit[0]==token: tile=hit[1]
                                else:
                                    f.seek((loc>>8)*4096)
                                    length,mode=struct.unpack('>IB',f.read(5))
                                    if not 1<=length<=(loc&255)*4096-4:raise ValueError('chunk length')
                                    if mode&128:
                                        external=local_file(folder,f'c.{x}.{z}.mcc')
                                        with external.open('rb') as c:data=c.read(8*1024*1024)
                                    else:data=f.read(length-1)
                                    pixels=surface(inflate(data,mode&127),x,z)
                                    tile=base64.b64encode(pixels).decode('ascii') if pixels is not None else None
                                    with self.lock:
                                        self.cache[key]=(token,tile)
                                        if len(self.cache)>4096:self.cache.popitem(last=False)
                                if tile is None:
                                    result['pending'].append([x,z,token])
                                else:
                                    result['tiles'].append([x,z,token,tile])
                            except (OSError,ValueError,KeyError,TypeError,IndexError,struct.error,zlib.error) as exc:
                                result['issues'].append([x,z,str(exc)[:100]])
                                result['unreadable']+=1
                except FileNotFoundError:
                    result['missing'].extend([x,z] for x,z,_ in rows)
                except OSError as exc:
                    result['issues'].extend([x,z,type(exc).__name__] for x,z,_ in rows)
                    result['unreadable']+=len(rows)
            return result
        finally:
            self.slots.release()
