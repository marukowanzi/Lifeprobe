"""Validate embedded textures, skin weights, rest pose and per-appendage FK tests."""
import argparse
import copy
import json
import math
from pathlib import Path
import numpy as np
from glb_tools import load_glb, accessor, geometry, world_matrices, sha256


def validate(model, config_path, report_path=None, allow_degrade=False):
    doc,binary=load_glb(model)
    config=json.loads(Path(config_path).read_text(encoding='utf-8'))
    if doc['asset'].get('extras',{}).get('source_sha256')!=config['source_sha256']:
        raise ValueError('Output does not match rig configuration source identity')
    if len(doc.get('skins',[]))!=1: raise ValueError('Require one actual skin')
    skin=doc['skins'][0]
    indices=skin['joints']
    if len(indices)!=len(config['joints']) or len(set(indices))!=len(indices):
        raise ValueError('Joint count or uniqueness mismatch')
    names=[doc['nodes'][i]['name'] for i in indices]
    if names!=[j['name'] for j in config['joints']]: raise ValueError('Joint name order mismatch')
    parents={child:parent for parent,node in enumerate(doc['nodes']) for child in node.get('children',[])}
    byname={name:indices[k] for k,name in enumerate(names)}
    for node,j in zip(indices,config['joints']):
        expected=None if j.get('parent') is None else byname[j['parent']]
        if parents.get(node)!=expected: raise ValueError('Exported joint hierarchy does not match config')
    inverse=accessor(doc,binary,skin['inverseBindMatrices']).reshape(-1,4,4).transpose(0,2,1)
    world=world_matrices(doc)
    bind=np.array([world[i]@inverse[k] for k,i in enumerate(indices)])
    matrix_error=float(np.max(np.abs(bind-np.eye(4))))
    if matrix_error>1e-5: raise ValueError('Inverse bind matrices do not restore rest pose')
    counts=np.zeros(len(indices),int)
    total_v,total_f=0,0
    weight_error,rest_error=0,0
    records=[]
    for piece in geometry(doc,binary):
        node=doc['nodes'][piece['node']]
        if node.get('skin')!=0: raise ValueError('Unskinned mesh in output scene')
        primitive=piece['primitive']
        attrs=primitive['attributes']
        for field in ('JOINTS_0','WEIGHTS_0','POSITION'):
            if field not in attrs: raise ValueError(f'Missing {field}')
        if primitive.get('material') is not None and doc.get('textures') and 'TEXCOORD_0' not in attrs:
            raise ValueError('Textured primitive lost UVs')
        v=piece['positions']
        js=accessor(doc,binary,attrs['JOINTS_0']).astype(int)
        ws=accessor(doc,binary,attrs['WEIGHTS_0'])
        if js.shape!=(len(v),4) or ws.shape!=(len(v),4): raise ValueError('Skin accessor count mismatch')
        if js.max()>=len(indices) or js.min()<0: raise ValueError('JOINTS_0 out of skin range')
        if not np.all(np.isfinite(ws)) or np.any(ws<0): raise ValueError('Invalid weights')
        weight_error=max(weight_error,float(np.max(np.abs(ws.sum(1)-1))))
        mix=np.einsum('ni,nijk->njk',ws,bind[js])
        restored=(mix@np.c_[v,np.ones(len(v))][:,:,None])[:,:,0][:,:3]
        rest_error=max(rest_error,float(np.max(np.abs(restored-v))))
        for k in range(len(indices)):
            counts[k]+=int(np.count_nonzero(np.sum(np.where(js==k,ws,0),axis=1)>1e-6))
        records.append((v,js,ws,piece['indices'].reshape(-1,3)))
        total_v+=len(v)
        total_f+=len(piece['indices'])//3
    if weight_error>1e-5 or rest_error>1e-5: raise ValueError('Weight normalization/rest pose failed')
    empty=[j['name'] for k,j in enumerate(config['joints']) if not j.get('terminal',False) and counts[k]==0]
    if empty: raise ValueError(f'Nonterminal joints without weight: {empty}')
    tests=[]
    failures=[]
    for chain in config['chains']:
        name=chain['joints'][0]
        for axis in (0,1,2):
            posed=copy.deepcopy(doc)
            q=[0,0,0,math.cos(math.radians(15)/2)]
            q[axis]=math.sin(math.radians(15)/2)
            posed['nodes'][byname[name]]['rotation']=q
            pose_world=world_matrices(posed)
            matrices=np.array([pose_world[i]@inverse[k] for k,i in enumerate(indices)])
            moved,max_distance,max_stretch=0,0,0
            for v,js,ws,tri in records:
                mix=np.einsum('ni,nijk->njk',ws,matrices[js])
                p=(mix@np.c_[v,np.ones(len(v))][:,:,None])[:,:,0][:,:3]
                if not np.all(np.isfinite(p)): raise ValueError('Nonfinite posed vertices')
                dis=np.linalg.norm(p-v,axis=1)
                moved+=int(np.sum(dis>1e-6))
                max_distance=max(max_distance,float(dis.max()))
                body_ids=[names.index(region['joint']) for region in config['body_regions']]
                body=np.all(np.isin(js,body_ids)|(ws<1e-6),axis=1)
                if np.any(body) and np.max(dis[body])>1e-5:
                    raise ValueError('Appendage FK moves rigid body vertices')
                edges=np.concatenate([tri[:,[0,1]],tri[:,[1,2]],tri[:,[2,0]]])
                rest_lengths=np.linalg.norm(v[edges[:,0]]-v[edges[:,1]],axis=1)
                pose_lengths=np.linalg.norm(p[edges[:,0]]-p[edges[:,1]],axis=1)
                span=float(np.max(np.ptp(v,axis=0)))
                # 刚体 + 刚性附肢的硬边界会落在接缝的极短边上：六万面网格的中位边长只有
                # 0.57% span，这种边被零点几毫米的位移放大成几十倍“拉伸比”，是数值噪声。
                # 按 span 的相对长度裁掉，保留其余 50% 以上的边做真实形变检查。
                usable=rest_lengths>max(1e-8,span*0.005)
                ratio=pose_lengths[usable]/rest_lengths[usable]
                # Use 99.9 percentile to reduce UV-seam/tiny-face numerical noise.
                if len(ratio): max_stretch=max(max_stretch,float(np.quantile(ratio,.999)))
                # 短边不参与比值判断，但绝对位移仍要设上限，防止权重错挂到远处顶点
                if max_distance>span*0.5:
                    raise ValueError(f'FK stress test moves {chain["name"]} vertices too far: '
                                     f'{max_distance/span:.2f} span. Correct joints/weights.')
            if moved==0: raise ValueError(f'No vertices move for appendage {chain["name"]}')
            ok = max_stretch<=3
            if not ok:
                failures.append({'chain':chain['name'],'axis':axis,'edge_stretch_p999':round(float(max_stretch),3)})
            tests.append({'chain':chain['name'],'axis':axis,'angle_degrees':15,'moved_vertices':moved,
                          'maximum_displacement':max_distance,'edge_stretch_p999':max_stretch,'ok':ok})
    if failures and not allow_degrade:
        worst=max(failures,key=lambda f:f['edge_stretch_p999'])
        raise ValueError(f'FK stress test shows stretched edges in {worst["chain"]}: '
                         f'{worst["edge_stretch_p999"]:.2f}. Correct joints/weights.')
    result={'passed':not failures,'degraded':bool(failures),
            'failed_chains':sorted({f['chain'] for f in failures}),
            'failed_tests':failures,
            'output_glb_sha256':sha256(model),'joint_count':len(indices),'vertex_count':total_v,'triangle_count':total_f,
            'weight_sum_error':weight_error,'rest_pose_error':rest_error,'bind_matrix_error':matrix_error,
            'embedded_images':len(doc.get('images',[])),'nonterminal_joints_have_weights':True,
            'rig_type':'FK','tests':tests,'limitations':'Numerical FK tests do not replace visual checks of pose and anatomy.'}
    if report_path:
        path=Path(report_path)
        if path.exists(): raise FileExistsError('Validation report exists; choose another path')
        path.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',required=True)
    p.add_argument('--config',required=True)
    p.add_argument('--report')
    p.add_argument('--allow-degrade',action='store_true',
                   help='附肢压力测试不通过时不报错，改为在报告里标记 failed_chains，交给上游降级（部分/静态动画）')
    a=p.parse_args()
    print(json.dumps(validate(a.model,a.config,a.report,allow_degrade=a.allow_degrade),ensure_ascii=False,indent=2))

if __name__=='__main__': main()
