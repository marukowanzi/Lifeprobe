import { test } from 'node:test';
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { readFileSync, existsSync } from 'node:fs';
import { resolve, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = resolve(dirname(fileURLToPath(import.meta.url)), '..');
test('EdgeOne publishes the atlas while preserving the local studio', () => {
  const studio = readFileSync(resolve(root, 'index.html'));
  execFileSync(process.execPath, ['deploy/build-edgeone.mjs'], { cwd: root });
  const output = resolve(root, 'dist/edgeone');
  assert.deepEqual(readFileSync(resolve(root, 'index.html')), studio);
  assert.deepEqual(readFileSync(resolve(output, 'index.html')), readFileSync(resolve(root, 'gallery.html')));
  assert.deepEqual(readFileSync(resolve(output, 'index.html')), readFileSync(resolve(output, 'gallery.html')));
  for (const path of ['.env', '.env.local', '.git', 'tools', 'work', 'js/app.js', 'js/agent.js']) {
    assert.equal(existsSync(resolve(output, path)), false, `${path} must not be deployed`);
  }
  const config = JSON.parse(readFileSync(resolve(root, 'edgeone.json')));
  assert.equal(config.outputDirectory, 'dist/edgeone');
  const catalog = JSON.parse(readFileSync(resolve(output, 'catalog.json')));
  for (const item of catalog.items.filter(item => item._frameSource)) {
    assert.ok(item.frames.length > 1);
    for (const frame of item.frames) assert.ok(existsSync(resolve(output, frame)), frame);
  }
});
