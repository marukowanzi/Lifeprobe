"""Minimal validated GLB 2.0 I/O. Reject unsupported geometry rather than lose it."""
import copy
import hashlib
import json
import struct
from pathlib import Path
import numpy as np

DTYPES = {5120: 'i1', 5121: 'u1', 5122: '<i2', 5123: '<u2', 5125: '<u4', 5126: '<f4'}
WIDTHS = {'SCALAR': 1, 'VEC2': 2, 'VEC3': 3, 'VEC4': 4, 'MAT2': 4, 'MAT3': 9, 'MAT4': 16}

def sha256(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as f:
        for data in iter(lambda: f.read(1024 * 1024), b''):
            h.update(data)
    return h.hexdigest()

def load_glb(path):
    data = Path(path).read_bytes()
    if len(data) < 20:
        raise ValueError('Truncated GLB')
    magic, version, length = struct.unpack_from('<III', data)
    if magic != 0x46546C67 or version != 2 or length != len(data):
        raise ValueError('Invalid GLB header/version/length')
    pos, doc, binary = 12, None, None
    while pos < length:
        if pos + 8 > length:
            raise ValueError('Truncated GLB chunk')
        size, kind = struct.unpack_from('<II', data, pos)
        if size % 4 or pos + 8 + size > length:
            raise ValueError('Invalid GLB chunk bounds/alignment')
        chunk = data[pos + 8:pos + 8 + size]
        if kind == 0x4E4F534A:
            doc = json.loads(chunk)
        elif kind == 0x004E4942:
            binary = bytearray(chunk)
        pos += 8 + size
    if doc is None or binary is None:
        raise ValueError('Require embedded JSON and BIN chunks')
    if len(doc.get('buffers', [])) != 1 or 'uri' in doc['buffers'][0]:
        raise ValueError('Require one embedded buffer')
    if doc['buffers'][0]['byteLength'] > len(binary):
        raise ValueError('Buffer exceeds BIN chunk')
    for v in doc.get('bufferViews', []):
        if v.get('buffer', 0) != 0 or v.get('byteOffset', 0) + v['byteLength'] > len(binary):
            raise ValueError('bufferView exceeds embedded buffer')
    for image in doc.get('images', []):
        if 'bufferView' not in image:
            raise ValueError('External image is not supported; embed images before rigging')
    return doc, binary

def accessor(doc, binary, idx):
    a = doc['accessors'][idx]
    if 'sparse' in a or 'bufferView' not in a:
        raise ValueError('Sparse/missing bufferView accessor not supported')
    v = doc['bufferViews'][a['bufferView']]
    if v.get('extensions', {}).get('EXT_meshopt_compression'):
        raise ValueError('Meshopt-compressed geometry must be decoded first')
    dt = np.dtype(DTYPES[a['componentType']])
    width = WIDTHS[a['type']]
    offset = v.get('byteOffset', 0) + a.get('byteOffset', 0)
    stride = v.get('byteStride', width * dt.itemsize)
    end = a.get('byteOffset', 0) + max(0, a['count'] - 1) * stride + width * dt.itemsize
    if end > v['byteLength'] or stride < width * dt.itemsize:
        raise ValueError('Accessor exceeds bufferView or has invalid stride')
    out = np.ndarray((a['count'], width), dtype=dt, buffer=binary, offset=offset,
                     strides=(stride, dt.itemsize)).copy()
    if a.get('normalized') and np.issubdtype(dt, np.integer):
        out = out.astype(float) / np.iinfo(dt).max
        if np.issubdtype(dt, np.signedinteger):
            out = np.maximum(out, -1)
    return out

def node_matrix(node):
    if 'matrix' in node:
        m = np.array(node['matrix'], float).reshape(4, 4).T
    else:
        t = np.eye(4)
        t[:3, 3] = node.get('translation', [0, 0, 0])
        x, y, z, w = node.get('rotation', [0, 0, 0, 1])
        if abs(x*x+y*y+z*z+w*w-1) > 1e-3:
            raise ValueError('Non-unit node quaternion')
        r = np.eye(4)
        r[:3, :3] = [[1-2*(y*y+z*z), 2*(x*y-z*w), 2*(x*z+y*w)],
                     [2*(x*y+z*w), 1-2*(x*x+z*z), 2*(y*z-x*w)],
                     [2*(x*z-y*w), 2*(y*z+x*w), 1-2*(x*x+y*y)]]
        m = t @ r @ np.diag([*node.get('scale', [1, 1, 1]), 1])
    if not np.all(np.isfinite(m)) or abs(np.linalg.det(m[:3, :3])) < 1e-12:
        raise ValueError('Invalid/singular node transform')
    return m

def world_matrices(doc):
    nodes, worlds = doc.get('nodes', []), {}
    def walk(i, parent, seen):
        if i in seen or i in worlds:
            raise ValueError('Cyclic or multiply-parented scene graph')
        m = parent @ node_matrix(nodes[i])
        worlds[i] = m
        for child in nodes[i].get('children', []):
            walk(child, m, seen | {i})
    roots = doc['scenes'][doc.get('scene', 0)].get('nodes', [])
    for i in roots:
        walk(i, np.eye(4), set())
    return worlds

def geometry(doc, binary):
    pieces = []
    for i, matrix in world_matrices(doc).items():
        node = doc['nodes'][i]
        if 'mesh' not in node:
            continue
        for primitive in doc['meshes'][node['mesh']]['primitives']:
            if primitive.get('mode', 4) != 4 or primitive.get('targets'):
                raise ValueError('Require triangular geometry without morph targets')
            if 'KHR_draco_mesh_compression' in primitive.get('extensions', {}):
                raise ValueError('Draco-compressed geometry must be decoded first')
            pos = accessor(doc, binary, primitive['attributes']['POSITION'])
            if not len(pos) or not np.all(np.isfinite(pos)):
                raise ValueError('Empty/nonfinite vertex positions')
            if 'indices' in primitive:
                indices = accessor(doc, binary, primitive['indices']).reshape(-1)
            else:
                indices = np.arange(len(pos), dtype=np.uint32)
            if len(indices) % 3 or indices.max() >= len(pos):
                raise ValueError('Invalid triangle indices')
            world = (np.c_[pos, np.ones(len(pos))] @ matrix.T)[:, :3]
            pieces.append({'node': i, 'primitive': primitive, 'matrix': matrix,
                           'positions': world, 'indices': indices})
    if not pieces:
        raise ValueError('No mesh in active GLB scene')
    return pieces

def add_array(doc, binary, arr, component, kind, target=None, bounds=False):
    arr = np.ascontiguousarray(arr, dtype=DTYPES[component])
    while len(binary) % 4:
        binary.append(0)
    offset = len(binary)
    raw = arr.tobytes()
    binary.extend(raw)
    vi = len(doc.setdefault('bufferViews', []))
    view = {'buffer': 0, 'byteOffset': offset, 'byteLength': len(raw)}
    if target is not None:
        view['target'] = target
    doc['bufferViews'].append(view)
    ai = len(doc.setdefault('accessors', []))
    item = {'bufferView': vi, 'componentType': component, 'count': len(arr), 'type': kind}
    if bounds:
        item['min'] = arr.reshape(len(arr), -1).min(0).tolist()
        item['max'] = arr.reshape(len(arr), -1).max(0).tolist()
    doc['accessors'].append(item)
    return ai

def save_glb(path, doc, binary):
    path = Path(path)
    if not path.parent.is_dir():
        raise ValueError('Output parent directory must exist')
    if path.exists():
        raise FileExistsError('Refuse to overwrite existing GLB; choose a new output path')
    while len(binary) % 4:
        binary.append(0)
    doc['buffers'] = [{'byteLength': len(binary)}]
    text = json.dumps(doc, ensure_ascii=False, separators=(',', ':')).encode()
    text += b' ' * (-len(text) % 4)
    data = (struct.pack('<III', 0x46546C67, 2, 28+len(text)+len(binary)) +
            struct.pack('<II', len(text), 0x4E4F534A) + text +
            struct.pack('<II', len(binary), 0x004E4942) + binary)
    with path.open('xb') as f:
        f.write(data)
