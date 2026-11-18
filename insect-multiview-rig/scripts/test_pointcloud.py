"""Reproducible offline point-cloud tests; keep files in explicit project test dir."""
import argparse
import io
import json
from pathlib import Path
import numpy as np
from PIL import Image
from glb_tools import add_array,save_glb,sha256
from export_pointcloud import sample_surface,write_ply,export,PLY_DTYPE


def test(work,model=None,validation=None):
    work=Path(work)
    if work.exists() or not work.parent.is_dir(): raise ValueError('Use a new project test directory whose parent exists')
    work.mkdir()
    doc={'asset':{'version':'2.0'},'nodes':[{'mesh':0,'translation':[2,3,4],'scale':[2,2,2]}],
         'scenes':[{'nodes':[0]}],'scene':0,'materials':[{'pbrMetallicRoughness':{'baseColorTexture':{'index':0}}}],
         'textures':[{'source':0,'sampler':0}],'samplers':[{'wrapS':33071,'wrapT':33071}]}
    binary=bytearray()
    positions=np.array([[0,0,0],[1,0,0],[0,1,0],[10,0,0],[12,0,0],[10,2,0]],float)
    normals=np.tile([0,0,1],(6,1))
    uv=np.array([[.25,.5]]*3+[[.75,.5]]*3)
    p=add_array(doc,binary,positions,5126,'VEC3',34962,True)
    n=add_array(doc,binary,normals,5126,'VEC3',34962)
    u=add_array(doc,binary,uv,5126,'VEC2',34962)
    indices=add_array(doc,binary,np.array([[0],[1],[2],[3],[4],[5],[0],[0],[0]]),5125,'SCALAR',34963)
    doc['meshes']=[{'primitives':[{'attributes':{'POSITION':p,'NORMAL':n,'TEXCOORD_0':u},'indices':indices,'material':0}]}]
    image=Image.new('RGB',(2,1)); image.putpixel((0,0),(255,0,0));image.putpixel((1,0),(0,0,255))
    f=io.BytesIO();image.save(f,format='PNG');raw=f.getvalue()
    view=len(doc['bufferViews']);doc['bufferViews'].append({'buffer':0,'byteOffset':len(binary),'byteLength':len(raw)})
    binary.extend(raw);doc['images']=[{'bufferView':view,'mimeType':'image/png'}]
    fixture=work/'fixture.glb';save_glb(fixture,doc,binary)
    xyz,normal,color,meta=sample_surface(fixture,100000,42,color_mode='texture')
    results=[]
    large=xyz[:,0]>10
    proportion=float(np.mean(large))
    assert abs(proportion-.8)<.01 and meta['degenerate_triangles_skipped']==1
    results.append({'name':'area_weighted_sampling_not_vertex_density','passed':True,'large_triangle_fraction':proportion})
    assert np.allclose(xyz[:,2],4) and np.all(xyz>=np.array([2,3,4])-1e-6) and np.all(xyz<=np.array([26,7,4])+1e-6)
    assert np.all((xyz[~large,0]-2)+(xyz[~large,1]-3)<=2+1e-6)
    assert np.all((xyz[large,0]-22)+(xyz[large,1]-3)<=4+1e-6)
    results.append({'name':'source_transforms_and_surface_membership','passed':True})
    assert np.allclose(normal,[0,0,1]) and np.allclose(np.linalg.norm(normal,axis=1),1)
    results.append({'name':'unit_normals','passed':True})
    assert np.all(color[~large]==[255,0,0]) and np.all(color[large]==[0,0,255])
    results.append({'name':'texture_RGB_UV_mapping','passed':True})
    again=sample_surface(fixture,100000,42,color_mode='texture')
    assert all(np.array_equal(a,b) for a,b in zip((xyz,normal,color),again[:3]))
    results.append({'name':'fixed_seed_reproducibility','passed':True})
    ply=work/'fixture.ply';checked=write_ply(ply,xyz,normal,color,meta)
    assert checked['passed'] and PLY_DTYPE.itemsize==27 and checked['points']==100000
    data=ply.read_bytes();header=data[:data.index(b'end_header\n')].decode()
    assert 'element vertex 100000' in header and 'element face' not in header and 'static_bind_pose_no_skeleton' in header
    results.append({'name':'binary_PLY_count_fields_and_roundtrip','passed':True})
    try:
        write_ply(ply,xyz,normal,color,meta);raise AssertionError('Overwrite allowed')
    except FileExistsError: pass
    wrong=work/'wrong_validation.json';wrong.write_text(json.dumps({'passed':True,'output_glb_sha256':'0'*64}))
    try:
        export(fixture,work/'should_not_exist.ply',wrong);raise AssertionError('Wrong source hash allowed')
    except ValueError: pass
    assert not (work/'should_not_exist.ply').exists()
    results.append({'name':'prevent_overwrite_and_mismatched_rig_validation','passed':True})
    green_xyz,green_normal,green_color,green_meta=sample_surface(fixture,100000,42)
    assert np.array_equal(green_xyz,xyz) and np.array_equal(green_normal,normal)
    assert green_color.dtype==np.uint8 and np.all(green_color==[57,255,20])
    assert green_meta['color_mode']=='neon-green' and green_meta['display_color_srgb']==[57,255,20]
    assert 'bloom' in green_meta['display_hint']
    results.append({'name':'default_neon_green_preserves_positions_and_normals','passed':True})
    fixture_validation=work/'fixture_validation.json'
    source_hash=sha256(fixture)
    fixture_validation.write_text(json.dumps({'passed':True,'output_glb_sha256':source_hash}))
    green_ply=work/'fixture_neon_green.ply'
    exported=export(fixture,green_ply,fixture_validation,100000,42,work/'neon_green_report.json')
    data=green_ply.read_bytes();offset=data.index(b'end_header\n')+len(b'end_header\n')
    header=data[:offset].decode();restored=np.frombuffer(data[offset:],dtype=PLY_DTYPE)
    assert 'comment color_mode neon-green' in header and 'render_hint emissive_points_bloom' in header
    assert all(np.all(restored[name]==value) for name,value in zip(('red','green','blue'),(57,255,20)))
    assert sha256(fixture)==source_hash and exported['ply_validation']['binary_roundtrip']
    report=json.loads((work/'neon_green_report.json').read_text())
    assert report['color_mode']=='neon-green' and report['display_color_srgb']==[57,255,20]
    results.append({'name':'neon_green_export_RGB_roundtrip_metadata_and_source_unchanged','passed':True})
    textured=work/'fixture_texture.ply'
    texture_meta=export(fixture,textured,fixture_validation,100000,42,color_mode='texture')
    data=textured.read_bytes();offset=data.index(b'end_header\n')+len(b'end_header\n')
    restored=np.frombuffer(data[offset:],dtype=PLY_DTYPE)
    assert np.array_equal(np.column_stack([restored[name] for name in ('red','green','blue')]),color)
    assert texture_meta['color_mode']=='texture'
    try:
        export(fixture,work/'invalid_mode.ply',fixture_validation,color_mode='invalid')
        raise AssertionError('Invalid color mode allowed')
    except ValueError: pass
    assert not (work/'invalid_mode.ply').exists()
    results.append({'name':'texture_export_compatibility_and_invalid_color_mode','passed':True})
    if model:
        if not validation: raise ValueError('Real rigged model test requires --validation')
        source_hash=sha256(model)
        real=export(model,work/'insect_pointcloud.ply',validation,100000,42,work/'insect_pointcloud_validation.json')
        assert source_hash==sha256(model) and real['ply_validation']['points']==100000 and real['static_point_cloud']
        results.append({'name':'real_rigged_insect_color_cloud_and_source_unchanged','passed':True,'points':real['point_count']})
    result={'passed':all(t['passed'] for t in results),'real_network_calls':0,'tests':results}
    (work/'results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return result

def main():
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--work-dir',required=True)
    p.add_argument('--model')
    p.add_argument('--validation')
    a=p.parse_args()
    print(json.dumps(test(a.work_dir,a.model,a.validation),ensure_ascii=False,indent=2))

if __name__=='__main__': main()
