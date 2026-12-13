#!/usr/bin/env python3
"""Prepare same-origin animation frames and a catalog for an EdgeOne upload.

Does not publish to COS or change the source catalog. Missing/legacy frames are
baked once locally; valid transparent frames are copied without changing them.
"""
import argparse
import hashlib
import json
from pathlib import Path
import shutil
from urllib.parse import urlsplit

import requests
from PIL import Image

import bake_frames

ROOT = Path(__file__).resolve().parent.parent
CACHE = ROOT / 'dist/gallery/edgeone-cache'


def download(ref, destination, catalog_dir):
    if ref.startswith(('https://', 'http://')):
        response = requests.get(ref, timeout=(10, 40))
        response.raise_for_status()
        destination.write_bytes(response.content)
    else:
        shutil.copyfile(catalog_dir / ref, destination)


def has_alpha(path):
    with Image.open(path) as image:
        return 'A' in image.getbands() and image.getextrema()[-1][0] < 255


def prepare(catalog_path, stage, only=()):
    catalog = json.loads(catalog_path.read_text())
    old_path = stage / 'catalog.json'
    existing = {item['id']: item for item in json.loads(old_path.read_text())['items']} if old_path.exists() else {}
    poses_path = ROOT / 'assets/gallery/pose-overrides.json'
    poses = json.loads(poses_path.read_text()) if poses_path.exists() else {}
    CACHE.mkdir(parents=True, exist_ok=True)
    baker_version = hashlib.sha256(
        (ROOT / 'js/garden-2d.js').read_bytes().split(b'function loadImage')[0]
        + (ROOT / 'js/cutout-particles.js').read_bytes()
        + (ROOT / 'tools/bake.html').read_bytes()
    ).hexdigest()
    for item in catalog['items']:
        if not item.get('cutout'):
            continue
        source = {key: item.get(key, default) for key, default in (
            ('cutout', ''), ('kind', 'ground'), ('display_layout', {}), ('frames', []))}
        if only and item['id'] not in only:
            previous = existing.get(item['id'])
            if previous and previous.get('_frameSource') == source:
                item.clear()
                item.update(previous)
            continue
        pose = poses.get(item['id'], {})
        if pose.get('cutout') != source['cutout']:
            pose = {}
        layout = {**source['display_layout']}
        if pose:
            layout.update(head=pose['head'], tail=pose['tail'])
        digest = hashlib.sha256(json.dumps([source, baker_version, pose], sort_keys=True).encode()).hexdigest()[:16]
        # Use the digest rather than source IDs as a filesystem path.
        cache = CACHE / digest
        manifest = cache / 'frames.json'
        names = json.loads(manifest.read_text()) if manifest.exists() else []
        if not names or not all((cache / name).is_file() for name in names):
            cache.mkdir(parents=True, exist_ok=True)
            refs = source['frames']
            valid = not pose and refs and all(urlsplit(ref).path.lower().endswith(('.webp', '.png')) for ref in refs)
            frames = []
            if valid:
                for i, ref in enumerate(refs):
                    path = cache / f'{i:02d}{Path(urlsplit(ref).path).suffix}'
                    download(ref, path, catalog_path.parent)
                    frames.append(path)
                valid = all(has_alpha(path) for path in frames)
            if not valid:
                print(f"Baking {item['id']} · {item.get('name', '')}", flush=True)
                cutout = cache / ('source' + (Path(urlsplit(source['cutout']).path).suffix or '.png'))
                download(source['cutout'], cutout, catalog_path.parent)
                frames = bake_frames.bake(cutout, source['kind'], layout, 0,
                                         cache / 'baked', timeout=180)
                if not all(has_alpha(path) for path in frames):
                    raise RuntimeError(f"Baked frames have no transparency: {item['id']}")
            names = [path.relative_to(cache).as_posix() for path in frames]
            manifest.write_text(json.dumps(names))
        target = stage / 'site-frames' / digest
        target.mkdir(parents=True, exist_ok=True)
        item['_frameSource'] = source
        item['display_layout'] = layout
        item['frames'] = []
        for name in names:
            path = cache / name
            shutil.copyfile(path, target / path.name)
            item['frames'].append(f'site-frames/{digest}/{path.name}')
        print(f"Ready {item['id']} · {len(names)} frames", flush=True)
    (stage / 'catalog.json').write_text(json.dumps(catalog, ensure_ascii=False, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--catalog', type=Path, default=ROOT / 'dist/gallery/catalog.json')
    parser.add_argument('--stage', type=Path, required=True)
    parser.add_argument('--only', nargs='*', default=[], help='only rebuild these IDs, preserving matching existing entries')
    args = parser.parse_args()
    args.stage.mkdir(parents=True, exist_ok=True)
    prepare(args.catalog.resolve(), args.stage.resolve(), args.only)
