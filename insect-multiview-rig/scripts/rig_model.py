"""Bind configurable insect FK joints to a textured GLB; no hardcoded insect landmarks."""
import argparse
import copy
import json
from pathlib import Path
import numpy as np
from glb_tools import load_glb, save_glb, accessor, geometry, add_array, sha256

AXES = {'XY':(0,1,2),'XZ':(0,2,1),'ZY':(2,1,0)}

def polygon_contains(points, polygon):
    poly = np.asarray(polygon,float)
    if poly.ndim!=2 or poly.shape[1]!=2 or len(poly)<3 or not np.all(np.isfinite(poly)):
        raise ValueError('Each body region needs a finite polygon with >=3 vertices')
    x,y=points[:,0],points[:,1]
    inside=np.zeros(len(points),dtype=bool)
    for a,b in zip(poly,np.roll(poly,-1,axis=0)):
        if abs(b[1]-a[1]) < 1e-12: continue
        crossing=((a[1]>y)!=(b[1]>y)) & (x<(b[0]-a[0])*(y-a[1])/(b[1]-a[1])+a[0])
        inside^=crossing
    return inside

def validate_config(config, model):
    if config.get('source_sha256')!=sha256(model):
        raise ValueError('source_sha256 mismatch: locate joints on this model, not a past specimen')
    if config.get('schema_version')!=1:
        raise ValueError('Require schema_version=1')
    joints=config.get('joints',[])
    if not 3<=len(joints)<65536:
        raise ValueError('Require 3..65535 joints')
    names=[j['name'] for j in joints]
    if len(set(names))!=len(names) or any(not isinstance(n,str) or not n for n in names):
        raise ValueError('Joint names must be unique nonempty strings')
    index={name:i for i,name in enumerate(names)}
    roots=[j for j in joints if j.get('parent') is None]
    if len(roots)!=1: raise ValueError('Require exactly one root joint')
    for i,j in enumerate(joints):
        pos=np.array(j['position'],float)
        if pos.shape!=(3,) or not np.all(np.isfinite(pos)):
            raise ValueError('Joint positions must be finite world-space XYZ')
        if j.get('parent') is not None and (j['parent'] not in index or index[j['parent']]>=i):
            raise ValueError('List joints in parent-before-child topological order')
    chains=config.get('chains',[])
    chain_names=[c['name'] for c in chains]
    if len(set(chain_names))!=len(chain_names): raise ValueError('Duplicate chain names')
    referenced=set()
    for c in chains:
        if c['kind'] not in ('leg','antenna','wing','mandible','other'):
            raise ValueError('Unsupported chain kind')
        ids=[index[name] for name in c['joints']]
        if len(ids)<3: raise ValueError('Every appendage needs at least 2 segments and a tip')
        if any(i in referenced for i in ids): raise ValueError('Appendage joint shared between chains')
        referenced.update(ids)
        if joints[ids[0]].get('parent') is None: raise ValueError('Appendage cannot begin at scene root')
        for a,b in zip(ids,ids[1:]):
            if joints[b]['parent']!=names[a]: raise ValueError('Chain does not match joint hierarchy')
            if np.linalg.norm(np.array(joints[a]['position'])-joints[b]['position'])<1e-7:
                raise ValueError('Zero-length appendage segment')
        if not joints[ids[-1]].get('terminal',False): raise ValueError('Appendage must finish at terminal tip')
    expected=config.get('anatomy',{'leg_chains':6,'antenna_chains':2})
    for kind,key in [('leg','leg_chains'),('antenna','antenna_chains')]:
        if key not in expected: raise ValueError('Declare expected leg_chains and antenna_chains')
        count=sum(c['kind']==kind for c in chains)
        if count!=expected[key]: raise ValueError(f'{kind} chains {count}, expected {expected[key]}')
    if not config.get('body_regions'): raise ValueError('Declare rigid body_regions before assigning appendages')
    for region in config['body_regions']:
        if region['joint'] not in index: raise ValueError('Body region joint missing')
        if region.get('projection','XY') not in AXES: raise ValueError('Unknown body projection')
    return joints,index,chains,index[roots[0]['name']]

def rig(model,config_path,output,report_path=None):
    model,output=Path(model),Path(output)
    if output.exists(): raise FileExistsError('Choose a new GLB output path; never overwrite source')
    if not output.parent.is_dir(): raise ValueError('Output parent directory must exist')
    if report_path:
        report_target=Path(report_path)
        if report_target.exists(): raise FileExistsError('Rig report already exists; choose a new path')
        if not report_target.parent.is_dir(): raise ValueError('Rig report parent directory must exist')
    config=json.loads(Path(config_path).read_text(encoding='utf-8'))
    joints,index,chains,root=validate_config(config,model)
    doc,binary=load_glb(model)
    if doc.get('skins') or doc.get('animations'):
        raise ValueError('Input already has skins/animations; use original unrigged generated GLB')
    pieces=geometry(doc,binary)
    original_joints=np.array([j['position'] for j in joints],float)
    allpos=np.concatenate([p['positions'] for p in pieces])
    span=float(np.max(np.ptp(allpos,axis=0)))
    if span<=1e-8: raise ValueError('Degenerate model bounds')
    origin=np.array(config.get('origin',original_joints[root]),float)
    scale=float(config.get('scale',1.0))
    if scale<=0 or not np.isfinite(scale): raise ValueError('Scale must be finite and positive')
    positions=(original_joints-origin)*scale
    segments=[]
    for c in chains:
        ids=[index[n] for n in c['joints']]
        for k,(a,b) in enumerate(zip(ids,ids[1:])):
            previous=ids[k-1] if k>0 else index[joints[a]['parent']]
            segments.append((a,b,previous,original_joints[a],original_joints[b],c['name']))
    if not segments: raise ValueError('No appendage segments')
    counts=np.zeros(len(joints),dtype=int)
    weight_sum=np.zeros(len(joints),float)
    total_vertices,total_triangles=0,0
    max_distance=0
    meshes,nodes=[],[]
    for piece in pieces:
        original=piece['positions']
        n=len(original)
        js=np.zeros((n,4),dtype=np.uint16)
        ws=np.zeros((n,4),dtype=np.float32)
        ws[:,0]=1
        js[:,0]=root
        assigned=np.zeros(n,bool)
        # 附肢管状区域先留给附肢：躯干凸包会把足根/触角根整段包进去，
        # 那几条链的关节就一个顶点都分不到（实拍照片生成的模型上很常见）。
        limb_near=np.zeros(n,bool)
        clearance=float(config.get('limb_clearance_ratio',0.02))*span
        for _a,_b,_prev,head,tail,_name in segments:
            ab=tail-head
            t=np.clip(((original-head)@ab)/np.dot(ab,ab),0,1)
            limb_near |= np.linalg.norm(original-(head+t[:,None]*ab),axis=1)<clearance
        # First declared body region wins. Use depth bands to handle dorsal overlap.
        for region in config['body_regions']:
            u,v,d=AXES[region.get('projection','XY')]
            inside=polygon_contains(original[:,[u,v]],region['polygon']) & ~assigned & ~limb_near
            if 'depth_range' in region:
                lo,hi=region['depth_range']
                if lo>hi: raise ValueError('Reversed body depth_range')
                inside &= (original[:,d]>=lo)&(original[:,d]<=hi)
            js[inside,0]=index[region['joint']]
            assigned|=inside
        outside=np.where(~assigned)[0]
        p=original[outside]
        best=np.full(len(p),np.inf)
        chosen=np.zeros(len(p),int)
        param=np.zeros(len(p),float)
        for si,(a,b,prev,head,tail,name) in enumerate(segments):
            ab=tail-head
            t=np.clip(((p-head)@ab)/np.dot(ab,ab),0,1)
            distance=np.sum((p-(head+t[:,None]*ab))**2,axis=1)
            use=distance<best
            best[use],chosen[use],param[use]=distance[use],si,t[use]
        if len(best): max_distance=max(max_distance,float(np.sqrt(best.max())))
        for si,(a,b,prev,head,tail,name) in enumerate(segments):
            selected=np.where(chosen==si)[0]
            vid=outside[selected]
            t=param[selected]
            if not len(vid): continue
            fraction=np.clip((t-.78)/.22,0,1)*.5
            second=np.full(len(vid),b,int)
            near=t<.2
            second[near]=prev
            fraction[near]=.5*(1-t[near]/.2)
            js[vid,0]=a
            js[vid,1]=second
            ws[vid,0]=1-fraction
            ws[vid,1]=fraction
        ws/=ws.sum(1,keepdims=True)
        for k in range(len(joints)):
            contribution=np.sum(np.where(js==k,ws,0),axis=1)
            counts[k]+=int(np.count_nonzero(contribution>1e-6))
            weight_sum[k]+=float(contribution.sum())
        prim=copy.deepcopy(piece['primitive'])
        prim['attributes']['POSITION']=add_array(doc,binary,((original-origin)*scale),5126,'VEC3',34962,True)
        prim['attributes']['JOINTS_0']=add_array(doc,binary,js,5123,'VEC4',34962)
        prim['attributes']['WEIGHTS_0']=add_array(doc,binary,ws,5126,'VEC4',34962)
        matrix=piece['matrix'][:3,:3]
        if 'NORMAL' in prim['attributes']:
            normals=accessor(doc,binary,prim['attributes']['NORMAL'])@np.linalg.inv(matrix)
            normals/=np.maximum(np.linalg.norm(normals,axis=1,keepdims=True),1e-12)
            prim['attributes']['NORMAL']=add_array(doc,binary,normals,5126,'VEC3',34962)
        if 'TANGENT' in prim['attributes']:
            tangents=accessor(doc,binary,prim['attributes']['TANGENT'])
            tangent_xyz=tangents[:,:3]@matrix.T
            if 'NORMAL' in prim['attributes']:
                tangent_xyz-=normals*np.sum(tangent_xyz*normals,axis=1,keepdims=True)
            tangent_xyz/=np.maximum(np.linalg.norm(tangent_xyz,axis=1,keepdims=True),1e-12)
            handed=tangents[:,3:4]*(1 if np.linalg.det(matrix)>0 else -1)
            prim['attributes']['TANGENT']=add_array(doc,binary,np.c_[tangent_xyz,handed],5126,'VEC4',34962)
        indices=piece['indices'].reshape(-1,3).copy()
        if np.linalg.det(matrix)<0: indices=indices[:,[0,2,1]]
        prim['indices']=add_array(doc,binary,indices.reshape(-1,1),5125,'SCALAR',34963)
        meshes.append({'name':f'InsectMesh_{len(meshes)}','primitives':[prim]})
        nodes.append({'name':f'InsectSkinned_{len(nodes)}','mesh':len(meshes)-1,'skin':0})
        total_vertices+=n
        total_triangles+=len(indices)
    limit=float(config.get('max_unassigned_distance_ratio',.16))
    if not 0<limit<=.3: raise ValueError('Use a reviewed distance ratio in (0,.3]')
    if max_distance>limit*span:
        raise ValueError(f'Unassigned vertex too far from appendage centerline: {max_distance/span:.3f} of model span. Fix body regions/landmarks or remove background geometry; do not raise limit blindly.')
    empty=[j['name'] for i,j in enumerate(joints) if not j.get('terminal',False) and counts[i]==0]
    if empty: raise ValueError(f'Nonterminal joints without influence: {empty}')
    offset=len(nodes)
    for i,j in enumerate(joints):
        parent=None if j.get('parent') is None else index[j['parent']]
        local=positions[i] if parent is None else positions[i]-positions[parent]
        node={'name':j['name'],'translation':local.tolist(),'rotation':[0,0,0,1],
              'extras':{'rigType':'FK','terminal':bool(j.get('terminal',False))}}
        children=[offset+k for k,item in enumerate(joints) if item.get('parent')==j['name']]
        if children: node['children']=children
        nodes.append(node)
    inverses=[]
    for pos in positions:
        m=np.eye(4)
        m[:3,3]=-pos
        inverses.append(m.T.reshape(16))
    ibm=add_array(doc,binary,np.array(inverses),5126,'MAT4')
    doc['meshes'],doc['nodes']=meshes,nodes
    doc['skins']=[{'name':'Insect_FK','joints':[offset+i for i in range(len(joints))],
                   'inverseBindMatrices':ibm,'skeleton':offset+root}]
    doc['scenes']=[{'name':'Rigged_Insect','nodes':list(range(offset))+[offset+root]}]
    doc['scene']=0
    corrections=[]
    for m in doc.get('materials',[]):
        ext=m.get('extensions',{}).get('KHR_materials_specular',{})
        if 'specularColorFactor' in ext:
            original=ext['specularColorFactor']
            ext['specularColorFactor']=[min(1,max(0,x)) for x in original]
            if ext['specularColorFactor']!=original: corrections.append('Clamp invalid specularColorFactor to glTF [0,1]')
    doc['asset']={'version':'2.0','generator':'insect-multiview-rig configurable FK skin',
                  'extras':{'source_sha256':config['source_sha256'],'rig':'FK','hasIK':False,
                            'anatomy':config.get('anatomy'),'referenceViews':config.get('reference_views',[]),
                            'scaleMeaning':'normalized' if scale!=1 else 'source model scale, not measured'}}
    save_glb(output,doc,binary)
    report={'model':str(output.resolve()),'bone_count':len(joints),'vertex_count':total_vertices,
            'triangle_count':total_triangles,'rig_type':'FK','has_ik':False,
            'max_influences':2,'max_centerline_distance_ratio':max_distance/span,'corrections':corrections,
            'chains':chains,'bones':[dict(j,index=i,node_index=offset+i,influenced_vertices=int(counts[i]),total_weight=float(weight_sum[i])) for i,j in enumerate(joints)]}
    if report_path:
        path=Path(report_path)
        if path.exists(): raise FileExistsError('Rig report already exists')
        path.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    return report

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',required=True)
    p.add_argument('--config',required=True)
    p.add_argument('--out',required=True)
    p.add_argument('--report')
    a=p.parse_args()
    print(json.dumps(rig(a.model,a.config,a.out,a.report),ensure_ascii=False,indent=2))

if __name__=='__main__': main()
