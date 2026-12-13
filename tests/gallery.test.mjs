import assert from 'node:assert/strict';
import { test } from 'node:test';
import { Garden2d } from '../js/garden-2d.js';
import { mergeBundledFrames, loadCatalog } from '../js/catalog.js';

function garden() {
  return Object.assign(Object.create(Garden2d.prototype), {
    w: 600, h: 1000, unit: 1, time: 0, shuttle: true, reduced: { matches: false },
    items: [], _extraNodes: new Map(), labels: { innerHTML: '' },
    _makeTag: () => ({ remove() {} }), _paintRing() {}
  });
}

test('at most eight specimens are in transit over multiple loops', () => {
  for (const count of [1, 5, 8, 11, 40]) {
    const g = garden();
    const items = Array.from({ length: count }, (_, i) => g._makeItem({ id: `${i}` }, 'ground', {}, i, count));
    let peak = 0;
    for (g.time = 0; g.time < 800; g.time += 0.7) {
      const visible = items.filter(it => g._onStage(it)).length;
      peak = Math.max(peak, visible);
      assert.ok(visible <= Math.min(count, 8));
    }
    assert.equal(peak, Math.min(count, 8));
  }
});

test('exploration changes per specimen and loop, stays bounded, and faces its motion', () => {
  const g = garden();
  for (let i = 0; i < 30; i++) {
    const it = g._makeItem({ id: `${i}` }, 'ground', {}, i, 11);
    const s = it.shuttle;
    let previousY = Infinity;
    let left = false, right = false;
    for (let v = 0.001; v < 0.999; v += 0.009) {
      g.time = s.delay + s.duration * v;
      const at = g._placeShuttle(it);
      assert.ok(at.x >= g.w * 0.20 && at.x <= g.w * 0.80);
      assert.ok(at.y < previousY);
      previousY = at.y;
      left ||= at.roll < -0.2;
      right ||= at.roll > 0.2;
      g.time -= 0.0001;
      const before = g._placeShuttle(it);
      g.time += 0.0002;
      const after = g._placeShuttle(it);
      const heading = Math.atan2(after.x - before.x, before.y - after.y);
      assert.ok(Math.abs(heading - at.roll) < 0.001, 'head must align with movement');
    }
    assert.ok(left && right, 'must visibly explore both sides');
    for (const knot of s.route.slice(1, -1)) {
      g.time = s.delay + knot.t * s.duration - 0.0001;
      const before = g._placeShuttle(it);
      g.time += 0.0002;
      const after = g._placeShuttle(it);
      assert.ok(Math.abs(before.roll - after.roll) < 0.001, 'no abrupt turns');
    }
    const oldRoute = JSON.stringify(s.route);
    g.time = s.delay + s.period + 30;
    g._placeShuttle(it);
    assert.notEqual(JSON.stringify(s.route), oldRoute);
  }
});

test('first specimen appears before slow animations finish; failed frames retain a preview', async () => {
  const oldImage = globalThis.Image;
  const oldWarn = console.warn;
  console.warn = () => {};
  globalThis.Image = class {
    set src(value) {
      if (!value) return;
      setTimeout(() => value.includes('broken') ? this.onerror?.() : this.onload?.(),
        value.includes('slow') ? 120 : 5);
    }
  };
  try {
    const g = garden();
    const rows = Array.from({ length: 11 }, (_, i) => ({ id: `${i}`, cutout: 'unused',
      frames: [`first-${i}.webp`, `${i === 9 ? 'broken' : 'slow'}-${i}.webp`] }));
    await g.setSpecimens(rows);
    assert.ok(g.items.some(it => it.sprite));
    assert.ok(g.items.some(it => !it.sprite || it.sprite.frames.length === 1));
    await g.loading;
    assert.equal(g.items[9].sprite.frames.length, 1);
    assert.equal(g.items[10].sprite.frames.length, 2);
    await g.setSpecimens([]);
    assert.equal(g.items.length, 0);
  } finally { globalThis.Image = oldImage; console.warn = oldWarn; }
});

test('bundled frames never replace updated source assets or discard new cloud entries', () => {
  const source = { cutout: 'https://example.com/1.webp?v=1', kind: 'ground', display_layout: { head: [0.5, 0.2] }, frames: [] };
  const remote = { items: [{ id: '1', name: 'New name', ...source }, { id: 'new', cutout: 'new.webp' }] };
  const bundle = { base: 'https://insect123.xyz/', items: [{ id: '1', _frameSource: source, frames: ['site-frames/1/00.webp'] }] };
  const merged = mergeBundledFrames(remote, bundle);
  assert.equal(merged.items[0].frames[0], 'https://insect123.xyz/site-frames/1/00.webp');
  assert.equal(merged.items[0].name, 'New name');
  assert.equal(merged.items.length, 2);
  for (const changed of [{ cutout: 'changed.webp' }, { display_layout: {} }, { frames: ['new.webp'] }]) {
    const updated = { ...remote, items: [{ ...remote.items[0], ...changed }] };
    assert.equal(mergeBundledFrames(updated, bundle).items[0], updated.items[0]);
  }
});

test('cloud failure falls back to the bundled catalog', async () => {
  const oldFetch = globalThis.fetch, oldLocation = globalThis.location;
  globalThis.location = { hostname: 'insect123.xyz', href: 'https://insect123.xyz/gallery.html' };
  globalThis.fetch = async url => {
    if (url.startsWith('https:')) throw new Error('offline');
    return { ok: true, json: async () => ({ items: [{ id: 'local', cutout: 'x.webp' }] }) };
  };
  try { assert.equal((await loadCatalog()).items[0].id, 'local'); }
  finally { globalThis.fetch = oldFetch; globalThis.location = oldLocation; }
});
