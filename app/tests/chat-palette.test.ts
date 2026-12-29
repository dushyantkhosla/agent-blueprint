import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { PALETTES, normalizePalette } from '../src/lib/palette.ts';

describe('app color palettes', () => {
  it('accepts each palette and falls back safely for missing or unknown values', () => {
    assert.deepEqual(PALETTES, [
      'bubblegum',
      'candyland',
      'catppuccin',
      'claude',
      'nature',
      'neo-brutalism',
      'starry-night',
      'soft-pop',
      'tangerine'
    ]);
    for (const palette of PALETTES) assert.equal(normalizePalette(palette), palette);
    assert.equal(normalizePalette(null), 'claude');
    assert.equal(normalizePalette('invalid'), 'claude');
  });

  it('defines light and dark colors for each additional palette', () => {
    const css = readFileSync(new URL('../src/app.css', import.meta.url), 'utf8');
    for (const palette of PALETTES.filter((name) => name !== 'claude')) {
      assert.ok(css.includes(`:root[data-palette="${palette}"] {`));
      assert.ok(css.includes(`:root.dark[data-palette="${palette}"] {`));
    }
  });

  it('initializes the palette globally and retains the previous chat setting', () => {
    const html = readFileSync(new URL('../src/app.html', import.meta.url), 'utf8');
    const controller = readFileSync(new URL('../src/lib/theme.svelte.ts', import.meta.url), 'utf8');
    assert.match(html, /agent\.theme\.palette/);
    assert.match(html, /agent\.chat\.palette/);
    assert.match(controller, /root\.dataset\.palette = this\.palette/);
    assert.match(controller, /LEGACY_PALETTE_STORAGE_KEY/);
  });
});
