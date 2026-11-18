"""Run source-locked rig regression tests without cloud calls or HTML generation."""
import argparse
import copy
import json
import math
from pathlib import Path
import numpy as np
from glb_tools import load_glb, save_glb, sha256, accessor, geometry
from rig_model import rig
from validate_rig import validate


def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--model',required=True,help='Previously generated unrigged GLB matching example config')
    p.add_argument('--config',default=str(Path(__file__).resolve().parents[1]/'assets'/'rig_config.example.json'))
    p.add_argument('--out',required=True,help='New test directory in current project')
    a=p.parse_args()
    out=Path(a.out)
    if not out.parent.is_dir() or out.exists(): raise ValueError('Require new output directory with existing parent')
    out.mkdir()
    source=Path(a.model)
    config=json.loads(Path(a.config).read_text(encoding='utf-8'))
    result={'cloud_calls':0,'tests':[]}
    target=out/'baseline.glb'
    rig(source,a.config,target,out/'baseline_rig.json')
    baseline=validate(target,a.config,out/'baseline_validation.json')
    result['tests'].append({'name':'baseline','passed':baseline['passed'],'joints':baseline['joint_count']})
    old,b=load_glb(source)
    new,nb=load_glb(target)
    orig_p=geometry(old,b)
    output_p=geometry(new,nb)
    assert len(orig_p)==len(output_p)
    for s,t in zip(orig_p,output_p):
        attrs=s['primitive']['attributes']
        if 'TEXCOORD_0' in attrs:
            uv=accessor(old,b,attrs['TEXCOORD_0'])
            uv2=accessor(new,nb,t['primitive']['attributes']['TEXCOORD_0'])
            assert np.array_equal(uv,uv2), 'UVs changed'
    assert len(old.get('images',[]))==len(new.get('images',[]))
    result['tests'].append({'name':'UV_and_embedded_textures_preserved','passed':True})
    bad=copy.deepcopy(config)
    bad['source_sha256']='0'*64
    (out/'wrong_config.json').write_text(json.dumps(bad),encoding='utf-8')
    try:
        rig(source,out/'wrong_config.json',out/'should_not_exist.glb')
        raise AssertionError('Wrong-model configuration was accepted')
    except ValueError as e:
        assert 'source_sha256 mismatch' in str(e)
    result['tests'].append({'name':'reject_landmarks_for_wrong_model','passed':True})
    # Rotate, translate and uniformly scale source world. This guards against
    # hardcoded beetle pixels or an assumption that the scene is at the origin.
    theta=math.radians(37)
    r=np.array([[math.cos(theta),-math.sin(theta),0],[math.sin(theta),math.cos(theta),0],[0,0,1]])
    t=np.array([2.0,.5,-.7]); scale=1.7
    roots=old['scenes'][old.get('scene',0)]['nodes']
    old['nodes'].append({'name':'Regression_Transform','children':roots,'translation':t.tolist(),
                         'rotation':[0,0,math.sin(theta/2),math.cos(theta/2)],'scale':[scale]*3})
    old['scenes'][old.get('scene',0)]['nodes']=[len(old['nodes'])-1]
    transformed=out/'transformed_source.glb'
    save_glb(transformed,old,b)
    config2=copy.deepcopy(config)
    config2['source_sha256']=sha256(transformed)
    config2['origin']=(t+scale*r@np.array(config['origin'])).tolist()
    config2['scale']=config['scale']/scale
    for j in config2['joints']:
        j['position']=(t+scale*r@np.array(j['position'])).tolist()
    for region in config2['body_regions']:
        if region.get('projection','XY')!='XY': raise ValueError('Regression fixture expects XY regions')
        region['polygon']=(t[:2]+scale*np.array(region['polygon'])@r[:2,:2].T).tolist()
        if 'depth_range' in region: region['depth_range']=[t[2]+scale*x for x in region['depth_range']]
    cfg2=out/'transformed_config.json'
    cfg2.write_text(json.dumps(config2),encoding='utf-8')
    target2=out/'transformed_rigged.glb'
    rig(transformed,cfg2,target2)
    checked=validate(target2,cfg2,out/'transformed_validation.json')
    result['tests'].append({'name':'arbitrary_scene_transform','passed':checked['passed']})
    # Variable antenna segmentation proves that 57 joints is not the engine default.
    config3=copy.deepcopy(config)
    remove=set()
    for c in config3['chains']:
        if c['kind']!='antenna': continue
        original=c['joints']
        keep=[original[i] for i in sorted(set([0,len(original)//3,2*len(original)//3,len(original)-1]))]
        remove.update(set(original)-set(keep))
        c['joints']=keep
        js={j['name']:j for j in config3['joints']}
        for parent,child in zip(keep,keep[1:]): js[child]['parent']=parent
    config3['joints']=[j for j in config3['joints'] if j['name'] not in remove]
    cfg3=out/'short_antenna_config.json'
    cfg3.write_text(json.dumps(config3),encoding='utf-8')
    target3=out/'short_antenna_rigged.glb'
    rig(source,cfg3,target3)
    checked=validate(target3,cfg3,out/'short_antenna_validation.json')
    assert checked['joint_count']!=baseline['joint_count']
    result['tests'].append({'name':'variable_antenna_joint_count','passed':checked['passed'],'joints':checked['joint_count']})
    result['passed']=all(x['passed'] for x in result['tests'])
    (out/'test_results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(result,ensure_ascii=False,indent=2))

if __name__=='__main__': main()
