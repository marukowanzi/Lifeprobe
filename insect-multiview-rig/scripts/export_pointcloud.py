"""Sample a validated rigged GLB rest surface into colored XYZ+normal binary PLY.
Point clouds are static, derived from the mesh, not independent scans or rigs.
"""
import argparse
import io
import json
from pathlib import Path
import numpy as np
from PIL import Image
from glb_tools import load_glb, accessor, geometry, world_matrices, sha256

PLY_DTYPE = np.dtype([(name,'<f4') for name in ('x','y','z','nx','ny','nz')]+[(name,'u1') for name in ('red','green','blue')])
NEON_GREEN = (57,255,20)
COLOR_MODES = ('neon-green','texture')

def srgb_to_linear(rgb):
    return np.where(rgb<=.04045, rgb/12.92, ((rgb+.055)/1.055)**2.4)

def linear_to_srgb(rgb):
    rgb=np.clip(rgb,0,1)
    return np.where(rgb<=.0031308, 12.92*rgb, 1.055*rgb**(1/2.4)-.055)

def wrap_index(index,size,mode):
    if mode==33071: return np.clip(index,0,size-1)
    if mode==10497: return index%size
    if mode==33648:
        index=index%(size*2)
        return np.where(index<size,index,size*2-1-index)
    raise ValueError('Unsupported texture wrap mode')

def texture_colors(doc,binary,info,uv,cache):
    texture=doc['textures'][info['index']]
    if texture.get('extensions') or 'source' not in texture:
        raise ValueError('Compressed/extension-based texture not supported; decode before exporting')
    image_id=texture['source']
    if image_id not in cache:
        view=doc['bufferViews'][doc['images'][image_id]['bufferView']]
        off=view.get('byteOffset',0)
        raw=bytes(binary[off:off+view['byteLength']])
        with Image.open(io.BytesIO(raw)) as im:
            cache[image_id]=np.asarray(im.convert('RGBA'),dtype=float)/255
    image=cache[image_id]
    extensions=info.get('extensions',{})
    if any(key!='KHR_texture_transform' for key in extensions):
        raise ValueError('Unsupported base color texture extension')
    transform=extensions.get('KHR_texture_transform',{})
    if transform:
        uv=uv*np.array(transform.get('scale',[1,1]))
        angle=transform.get('rotation',0)
        rotation=np.array([[np.cos(angle),-np.sin(angle)],[np.sin(angle),np.cos(angle)]])
        uv=uv@rotation.T+np.array(transform.get('offset',[0,0]))
    h,w=image.shape[:2]
    sampler=doc.get('samplers',[])[texture['sampler']] if 'sampler' in texture else {}
    sx,sy=sampler.get('wrapS',10497),sampler.get('wrapT',10497)
    x,y=uv[:,0]*w-.5,uv[:,1]*h-.5
    x0,y0=np.floor(x).astype(np.int64),np.floor(y).astype(np.int64)
    fx,fy=(x-x0)[:,None],(y-y0)[:,None]
    # Interpolate base-color RGB in linear color space, as specified by glTF.
    linear=image.copy()
    linear[:,:,:3]=srgb_to_linear(linear[:,:,:3])
    def tex(ix,iy): return linear[wrap_index(iy,h,sy),wrap_index(ix,w,sx)]
    return ((1-fx)*(1-fy)*tex(x0,y0)+fx*(1-fy)*tex(x0+1,y0)+
            (1-fx)*fy*tex(x0,y0+1)+fx*fy*tex(x0+1,y0+1))

def assert_rest_skin(doc,binary):
    world=world_matrices(doc)
    for node_index,matrix in world.items():
        node=doc['nodes'][node_index]
        if 'mesh' not in node or 'skin' not in node: continue
        # The rigging engine bakes source coordinates into identity mesh nodes.
        if np.max(np.abs(matrix-np.eye(4)))>1e-5:
            raise ValueError('Skinned mesh has unbaked transforms; cannot safely export matching rest surface')
        skin=doc['skins'][node['skin']]
        inverse=accessor(doc,binary,skin['inverseBindMatrices']).reshape(-1,4,4).transpose(0,2,1)
        for k,joint in enumerate(skin['joints']):
            if joint not in world or np.max(np.abs(world[joint]@inverse[k]-np.eye(4)))>1e-5:
                raise ValueError('GLB is not in verified bind/rest pose; evaluate skin before sampling')

def sample_surface(model,count=100000,seed=42,color_mode='neon-green'):
    if color_mode not in COLOR_MODES: raise ValueError('Color mode must be neon-green or texture')
    if not 1000<=count<=2000000: raise ValueError('Point count must be 1000..2000000')
    doc,binary=load_glb(model)
    assert_rest_skin(doc,binary)
    pieces=geometry(doc,binary)
    triangles,areas=[],[]
    skipped=0
    for piece in pieces:
        tri=piece['indices'].reshape(-1,3)
        vertices=piece['positions']
        area=.5*np.linalg.norm(np.cross(vertices[tri[:,1]]-vertices[tri[:,0]],vertices[tri[:,2]]-vertices[tri[:,0]]),axis=1)
        valid=np.isfinite(area)&(area>1e-15)
        if not np.all(np.isfinite(area)): raise ValueError('Nonfinite triangle area')
        skipped+=int(np.sum(~valid))
        triangles.append(tri[valid]); areas.append(area[valid])
    allarea=np.concatenate(areas)
    if not len(allarea) or allarea.sum()<=0: raise ValueError('No nondegenerate surface to sample')
    rng=np.random.default_rng(seed)
    selected=rng.choice(len(allarea),size=count,replace=True,p=allarea/allarea.sum())
    r=rng.random((count,2)); root=np.sqrt(r[:,0])
    bary=np.c_[1-root,root*(1-r[:,1]),root*r[:,1]]
    xyz=np.empty((count,3)); normals=np.empty((count,3)); rgb=np.empty((count,3),dtype=np.uint8)
    offset=0; cache={}; piece_counts=[]
    for piece,tri in zip(pieces,triangles):
        rows=np.where((selected>=offset)&(selected<offset+len(tri)))[0]
        ids=tri[selected[rows]-offset]; offset+=len(tri)
        piece_counts.append(len(rows))
        if not len(rows): continue
        weights=bary[rows]
        vertices=piece['positions'][ids]
        xyz[rows]=np.einsum('ni,nij->nj',weights,vertices)
        face=np.cross(vertices[:,1]-vertices[:,0],vertices[:,2]-vertices[:,0])
        face/=np.linalg.norm(face,axis=1,keepdims=True)
        attrs=piece['primitive']['attributes']
        if 'NORMAL' in attrs:
            source=accessor(doc,binary,attrs['NORMAL'])@np.linalg.inv(piece['matrix'][:3,:3])
            source/=np.maximum(np.linalg.norm(source,axis=1,keepdims=True),1e-15)
            normal=np.einsum('ni,nij->nj',weights,source[ids])
            length=np.linalg.norm(normal,axis=1,keepdims=True)
            normal=np.where(length>1e-12,normal/np.maximum(length,1e-12),face)
        else: normal=face
        normals[rows]=normal
        mat_id=piece['primitive'].get('material')
        material=doc['materials'][mat_id] if mat_id is not None else {}
        if material.get('alphaMode','OPAQUE')!='OPAQUE':
            raise ValueError('Masked/blended surfaces need alpha-aware sampling, not supported in this version')
        if color_mode=='neon-green':
            rgb[rows]=NEON_GREEN
            continue
        pbr=material.get('pbrMetallicRoughness',{})
        color=np.tile(np.array(pbr.get('baseColorFactor',[1,1,1,1]),float),(len(rows),1))
        info=pbr.get('baseColorTexture')
        if info:
            transform=info.get('extensions',{}).get('KHR_texture_transform',{})
            coord=transform.get('texCoord',info.get('texCoord',0))
            key=f'TEXCOORD_{coord}'
            if key not in attrs: raise ValueError('Base color texture UV coordinates missing')
            uv=np.einsum('ni,nij->nj',weights,accessor(doc,binary,attrs[key])[ids])
            if not np.all(np.isfinite(uv)): raise ValueError('Nonfinite texture coordinates')
            color*=texture_colors(doc,binary,info,uv,cache)
        if 'COLOR_0' in attrs:
            vertex_color=accessor(doc,binary,attrs['COLOR_0'])[ids]
            vertex_color=np.einsum('ni,nij->nj',weights,vertex_color)
            if vertex_color.shape[1] not in (3,4): raise ValueError('Invalid vertex color accessor')
            color[:,:vertex_color.shape[1]]*=vertex_color
        if not np.all(np.isfinite(color)): raise ValueError('Nonfinite sampled colors')
        rgb[rows]=np.round(linear_to_srgb(color[:,:3])*255).astype(np.uint8)
    bounds=np.array([np.concatenate([p['positions'] for p in pieces]).min(0),np.concatenate([p['positions'] for p in pieces]).max(0)])
    if not np.all(np.isfinite(xyz)) or not np.all(np.isfinite(normals)): raise ValueError('Nonfinite sampled coordinates/normals')
    if np.max(np.abs(np.linalg.norm(normals,axis=1)-1))>1e-5: raise ValueError('Sampled normals are not unit length')
    if np.any(xyz<bounds[0]-1e-6) or np.any(xyz>bounds[1]+1e-6): raise ValueError('Sample outside source world bounds')
    meta={'source_glb_sha256':sha256(model),'point_count':count,'seed':seed,
          'sampling':'triangle_area_weighted_uniform_surface','coordinate_frame':'source GLB world coordinates at bind/rest pose',
          'source_bounds':bounds.tolist(),'cloud_bounds':[xyz.min(0).tolist(),xyz.max(0).tolist()],
          'surface_area':float(allarea.sum()),'degenerate_triangles_skipped':skipped,
          'points_per_primitive':piece_counts,'color_mode':color_mode,
          'color':'uniform neon green sRGB uint8' if color_mode=='neon-green' else 'base color sRGB uint8, excluding lighting and normal-map detail',
          'display_hint':'emissive points with bloom' if color_mode=='neon-green' else 'source texture vertex colors',
          'static_point_cloud':True,'rigged':False,'independent_scan':False}
    if color_mode=='neon-green': meta['display_color_srgb']=list(NEON_GREEN)
    return xyz,normals,rgb,meta

def write_ply(path,xyz,normals,colors,metadata):
    path=Path(path)
    if path.exists(): raise FileExistsError('Point cloud exists; choose a new output path')
    if not path.parent.is_dir(): raise ValueError('PLY output parent must exist')
    n=len(xyz)
    if xyz.shape!=(n,3) or normals.shape!=(n,3) or colors.shape!=(n,3) or n==0:
        raise ValueError('Point cloud fields have invalid shape')
    points=np.empty(n,dtype=PLY_DTYPE)
    for i,name in enumerate(('x','y','z')): points[name]=xyz[:,i]
    for i,name in enumerate(('nx','ny','nz')): points[name]=normals[:,i]
    for i,name in enumerate(('red','green','blue')): points[name]=colors[:,i]
    appearance=f'comment color_mode {metadata.get("color_mode","texture")}\n'
    if metadata.get('color_mode')=='neon-green':
        appearance+='comment render_hint emissive_points_bloom\n'
    header=('ply\nformat binary_little_endian 1.0\ncomment derived_mesh_surface_not_independent_scan\n'
            'comment static_bind_pose_no_skeleton\ncomment source_glb_sha256 '+metadata['source_glb_sha256']+
            f'\ncomment seed {metadata["seed"]}\n'+appearance+f'element vertex {n}\n'+
            ''.join('property float '+name+'\n' for name in ('x','y','z','nx','ny','nz'))+
            ''.join('property uchar '+name+'\n' for name in ('red','green','blue'))+'end_header\n').encode('ascii')
    with path.open('xb') as f:
        f.write(header); f.write(points.tobytes())
    # Read back all fields rather than trusting write completion.
    data=path.read_bytes(); offset=data.index(b'end_header\n')+len(b'end_header\n')
    if len(data)-offset!=n*PLY_DTYPE.itemsize: raise ValueError('PLY payload size mismatch')
    restored=np.frombuffer(data[offset:],dtype=PLY_DTYPE)
    if not np.array_equal(restored,points): raise ValueError('PLY binary roundtrip mismatch')
    return {'passed':True,'bytes':len(data),'points':n,'fields':list(PLY_DTYPE.names),'binary_roundtrip':True}

def export(model,out,validation,points=100000,seed=42,report=None,color_mode='neon-green'):
    if report and (Path(report).exists() or not Path(report).parent.is_dir()):
        raise ValueError('Choose a new report path with existing parent')
    checked=json.loads(Path(validation).read_text(encoding='utf-8'))
    if checked.get('passed') is not True or checked.get('output_glb_sha256')!=sha256(model):
        raise ValueError('Require passed rig validation report matching the final GLB SHA256; regenerate validation after any model change')
    xyz,normals,colors,meta=sample_surface(model,points,seed,color_mode)
    meta['ply_validation']=write_ply(out,xyz,normals,colors,meta)
    meta['output']=str(Path(out).resolve())
    if report: Path(report).write_text(json.dumps(meta,ensure_ascii=False,indent=2),encoding='utf-8')
    return meta

def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model',required=True)
    parser.add_argument('--out',required=True)
    parser.add_argument('--validation',required=True,help='Matching passed validate_rig.py report')
    parser.add_argument('--points',type=int,default=100000)
    parser.add_argument('--seed',type=int,default=42)
    parser.add_argument('--color-mode',choices=COLOR_MODES,default='neon-green',help='Neon green point colors by default; texture preserves source RGB')
    parser.add_argument('--report')
    a=parser.parse_args()
    print(json.dumps(export(a.model,a.out,a.validation,a.points,a.seed,a.report,a.color_mode),ensure_ascii=False,indent=2))

if __name__=='__main__': main()
