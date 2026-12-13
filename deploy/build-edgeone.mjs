/** Build the public atlas; the repository's index.html remains the local studio. */
import { cpSync, mkdirSync, readFileSync, rmSync, writeFileSync, existsSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
const output = resolve(root, 'dist/edgeone');
const readJson = path => JSON.parse(readFileSync(resolve(root, path), 'utf8'));
const stable = value => JSON.stringify(value, (_, v) =>
  v && typeof v === 'object' && !Array.isArray(v)
    ? Object.fromEntries(Object.keys(v).sort().map(key => [key, v[key]])) : v);
const sourceOf = item => ({ cutout: item.cutout, kind: item.kind || 'ground',
  display_layout: item.display_layout || {}, frames: item.frames || [] });

rmSync(output, { recursive: true, force: true });
mkdirSync(output, { recursive: true });
const copy = (from, to = from) => {
  const target = resolve(output, to);
  mkdirSync(dirname(target), { recursive: true });
  cpSync(resolve(root, from), target, { recursive: true });
};

// Explicit allowlist: no studio code, credentials, work files, or Git metadata.
for (const path of [
  'gallery.html', 'css/app.css', 'css/gallery.css', 'css/place-cocoon.css',
  'js/gallery.js', 'js/garden-2d.js', 'js/cutout-particles.js', 'js/catalog.js',
  'js/specimen.js', 'js/species.js', 'js/viewport.js', 'js/model-screen.js',
  'js/forest-bg.js', 'js/lightbox.js', 'js/idle-preset.js', 'js/ecology-bg.js',
  'assets/model-forest.webp', 'assets/lightbox/enclosure.bin',
  'assets/media', 'lib-external'
]) copy(path);
copy('gallery.html', 'index.html');
copy('deploy/edgeone.json', 'edgeone.json');

// Published cloud entries stay authoritative. The bundle only supplies matching frames.
const catalog = readJson('dist/gallery/catalog.json');
const cached = readJson('assets/gallery/catalog.json');
const byId = new Map(cached.items.map(item => [item.id, item]));
catalog.items = catalog.items.map(item => {
  const previous = byId.get(item.id);
  if (previous?._frameSource && stable(previous._frameSource) === stable(sourceOf(item))) {
    for (const frame of previous.frames) copy(`assets/gallery/${frame}`, frame);
    return { ...item, display_layout: previous.display_layout || item.display_layout,
      frames: previous.frames, _frameSource: previous._frameSource };
  }
  return item;
});

// Keep relative assets working for entries that have not yet been uploaded to COS.
for (const item of catalog.items) {
  for (const asset of [item.glb, item.cutout, item.ply, ...(item.frames || [])].filter(Boolean)) {
    if (/^(https?:)?\/\//.test(asset) || asset.startsWith('site-frames/')) continue;
    const path = asset.split('?')[0].replace(/^\.\//, '');
    const source = resolve(root, 'dist/gallery', path);
    if (!source.startsWith(resolve(root, 'dist/gallery') + '/')) throw new Error('Invalid catalog path');
    if (!existsSync(source)) throw new Error(`Missing public asset: ${path}`);
    copy(`dist/gallery/${path}`, path);
  }
}
writeFileSync(resolve(output, 'catalog.json'), JSON.stringify(catalog, null, 2) + '\n');
console.log(`Public atlas built: ${output} (${catalog.items.length} specimens)`);
