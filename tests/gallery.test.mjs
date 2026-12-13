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

test('entries cover the bottom edge without sharing one central lane', () => {
  const g = garden();
  for (let batch = 0; batch < 5; batch++) {
    const routes = Array.from({ length: 8 }, () => g._newShuttleRoute());
    const starts = routes.map(route => route[0].x);
    assert.equal(new Set(starts.map(x => Math.floor((x - 0.08) / 0.84 * 8))).size, 8);
    assert.ok(Math.min(...starts) < 0.20 && Math.max(...starts) > 0.80);
    assert.equal(new Set(routes.map(route => route[1].y)).size, 8, 'turns must not share a horizontal track');
  }
});

test('slow exploration includes sideways stretches, smooth turns and head-first movement', () => {
  const g = garden();
  for (let i = 0; i < 50; i++) {
    const it = g._makeItem({ id: `${i}` }, 'ground', {}, i, 11);
    const s = it.shuttle;
    assert.equal(s.duration, 180);
    let left = false, right = false, sideways = 0, samples = 0;
    for (let v = 0.001; v < 0.999; v += 0.006) {
      g.time = s.delay + s.duration * v;
      const at = g._placeShuttle(it);
      assert.ok(at.x >= g.w * 0.03 && at.x <= g.w * 0.97);
      assert.ok(at.y >= g.h * 0.10 && at.y <= g.h * 1.06);
      left ||= at.roll < -0.4;
      right ||= at.roll > 0.4;
      g.time -= 0.0001;
      const before = g._placeShuttle(it);
      g.time += 0.0002;
      const after = g._placeShuttle(it);
      const dx = after.x - before.x, dy = after.y - before.y;
      const heading = Math.atan2(dx, -dy);
      assert.ok(Math.abs(heading - at.roll) < 0.001, 'head must align with movement');
      const speed = Math.hypot(dx, dy) / 0.0002;
      const average = s.arc[s.arc.length - 1].length / s.duration;
      assert.ok(Math.abs(speed / average - 1) < 0.08, 'turns must not produce speed bursts');
      assert.ok(speed < g.h * 0.015, 'travel must stay slow');
      if (Math.abs(dx) > Math.abs(dy)) sideways++;
      samples++;
    }
    assert.ok(left && right, 'must visibly explore both sides');
    assert.ok(sideways / samples > 0.15, 'must spend time actually moving sideways');
    for (let j = 1; j < s.route.length - 1; j++) {
      const u = j / (s.route.length - 1);
      const before = g._routePoint(s.route, u - 1e-7);
      const after = g._routePoint(s.route, u + 1e-7);
      assert.ok(Math.abs(Math.atan2(before.dx, -before.dy) - Math.atan2(after.dx, -after.dy)) < 0.001);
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
  const correctedLayout = { head: [0.5, 0.6], tail: [0.5, 0.4] };
  const bundle = { base: 'https://insect123.xyz/', items: [{ id: '1', display_layout: correctedLayout, _frameSource: source, frames: ['site-frames/1/00.webp'] }] };
  const merged = mergeBundledFrames(remote, bundle);
  assert.equal(merged.items[0].frames[0], 'https://insect123.xyz/site-frames/1/00.webp');
  assert.equal(merged.items[0].name, 'New name');
  assert.deepEqual(merged.items[0].display_layout, correctedLayout);
  assert.deepEqual(remote.items[0].display_layout, source.display_layout);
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
