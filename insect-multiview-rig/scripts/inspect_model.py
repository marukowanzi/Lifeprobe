"""Render local orthographic PNGs and map pixels to actual GLB world coordinates."""
import argparse
import io
import json
from pathlib import Path
import numpy as np
from PIL import Image, ImageDraw
from glb_tools import load_glb, accessor, geometry, sha256

PROJECTIONS = {'XY': (0, 1, 2), 'XZ': (0, 2, 1), 'ZY': (2, 1, 0)}

def render(model, out):
    out = Path(out)
    if not out.parent.is_dir():
        raise ValueError('Output parent must exist')
    out.mkdir(exist_ok=True)
    doc, binary = load_glb(model)
    pieces = geometry(doc, binary)
    points = np.concatenate([p['positions'] for p in pieces])
    meshes = []
    for piece in pieces:
        p, v = piece['primitive'], piece['positions']
        tri = piece['indices'].reshape(-1, 3)
        colors = np.full((len(tri), 3), [142, 106, 55], dtype=np.uint8)
        mat = doc.get('materials', [{}])[p.get('material', 0)] if doc.get('materials') else {}
        pbr = mat.get('pbrMetallicRoughness', {})
        if 'baseColorTexture' in pbr and 'TEXCOORD_0' in p['attributes']:
            texture = doc['textures'][pbr['baseColorTexture']['index']]
            im = doc['images'][texture['source']]
            view = doc['bufferViews'][im['bufferView']]
            offset = view.get('byteOffset', 0)
            tex = np.asarray(Image.open(io.BytesIO(bytes(binary[offset:offset+view['byteLength']]))).convert('RGB'))
            uv = accessor(doc, binary, p['attributes']['TEXCOORD_0'])[tri].mean(1)
            uv = np.clip(uv, 0, 1)
            colors = tex[np.minimum((uv[:,1]*tex.shape[0]).astype(int),tex.shape[0]-1),
                         np.minimum((uv[:,0]*tex.shape[1]).astype(int),tex.shape[1]-1)]
        elif 'baseColorFactor' in pbr:
            colors[:] = np.array(pbr['baseColorFactor'][:3])*255
        meshes.append((v, tri, colors))
    meta = {'source_sha256': sha256(model), 'bounds': [points.min(0).tolist(), points.max(0).tolist()],
            'vertices': len(points), 'triangles': sum(len(m[1]) for m in meshes), 'projections': {}}
    sheet = Image.new('RGB', (2400, 1600), 'white')
    for col, (label, (u, v, depth)) in enumerate(PROJECTIONS.items()):
        scale = 680 / max(np.ptp(points[:,u]), np.ptp(points[:,v]))
        xmin, ymax = float(points[:,u].min()), float(points[:,v].max())
        meta['projections'][label] = {'axes': [u,v,depth], 'scale':float(scale),
                                    'u_min':xmin,'v_max':ymax,'offset':[60,70],'panel_size':[800,800]}
        for row, side in enumerate((1, -1)):
            image = Image.new('RGB', (800,800), '#f8fafc')
            draw = ImageDraw.Draw(image)
            # Sort all triangles across meshes, not just within each mesh.
            triangles, colors, distances = [], [], []
            for xyz, idx, rgb in meshes:
                px = (xyz[:,u]-xmin)*scale+60
                py = (ymax-xyz[:,v])*scale+70
                triangles.extend(np.stack([px,py],axis=1)[idx])
                colors.extend(rgb)
                distances.extend(xyz[idx,depth].mean(1)*side)
            for j in np.argsort(distances):
                draw.polygon([tuple(x) for x in triangles[j]], fill=tuple(int(c) for c in colors[j]))
            for tick in range(100,800,100):
                draw.line((tick,50,tick,760),fill='#a6b5c4',width=1)
                draw.line((40,tick,760,tick),fill='#a6b5c4',width=1)
                draw.text((tick+2,45),str(tick),fill='#111111')
                draw.text((20,tick+2),str(tick),fill='#111111')
            draw.text((30,15),f'{label} depth {side:+d}; local pixels; source {meta["source_sha256"][:12]}',fill='#111111')
            filename = f'{label}_{"plus" if side==1 else "minus"}.png'
            image.save(out/filename)
            sheet.paste(image,(col*800,row*800))
    sheet.save(out/'orthographic.jpg', quality=93)
    (out/'projection.json').write_text(json.dumps(meta,indent=2),encoding='utf-8')
    return meta

def pick(model, metadata, projection, coords):
    doc,binary = load_glb(model)
    if sha256(model) != metadata['source_sha256']:
        raise ValueError('Projection metadata belongs to a different GLB')
    xyz = np.concatenate([p['positions'] for p in geometry(doc,binary)])
    p = metadata['projections'][projection]
    u,v,d = p['axes']
    px,py = coords[:2]
    world = np.zeros(3)
    world[u] = (px-p['offset'][0])/p['scale']+p['u_min']
    world[v] = p['v_max']-(py-p['offset'][1])/p['scale']
    distance = np.sum((xyz[:,[u,v]]-world[[u,v]])**2,axis=1)
    ids = np.argsort(distance)[:min(64,len(xyz))]
    world[d] = coords[2] if len(coords)==3 else float(np.median(xyz[ids,d]))
    return {'position':world.tolist(),'nearest_projected_distance':float(np.sqrt(distance[ids[0]])),
            'depth_interval': [float(xyz[ids,d].min()),float(xyz[ids,d].max())],
            'warning':'Depth median is an estimate: cross-check another projection, especially overlapping limbs.'}

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',required=True)
    p.add_argument('--out')
    p.add_argument('--metadata')
    p.add_argument('--projection',choices=PROJECTIONS)
    p.add_argument('--point',type=float,nargs='+')
    args=p.parse_args()
    if args.point:
        if len(args.point) not in (2,3) or not args.metadata or not args.projection:
            p.error('--point needs 2 or 3 numbers, --metadata and --projection')
        result=pick(args.model,json.loads(Path(args.metadata).read_text()),args.projection,args.point)
    else:
        if not args.out: p.error('--out is required for rendering')
        result=render(args.model,args.out)
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__':
    main()
