import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { FONTS, normalizeFont } from '../src/lib/font.ts';

describe('app font presets', () => {
  it('accepts each font and falls back safely for missing or unknown values', () => {
    assert.deepEqual(FONTS, [
      'jetbrains-mono',
      'fira-code',
      'google-sans-code',
      'dm-mono',
      'geist-mono'
    ]);
    for (const font of FONTS) assert.equal(normalizeFont(font), font);
    assert.equal(normalizeFont(null), 'jetbrains-mono');
    assert.equal(normalizeFont('invalid'), 'jetbrains-mono');
  });

  it('wires each font preset into CSS and applies data-font globally', () => {
    const css = readFileSync(new URL('../src/app.css', import.meta.url), 'utf8');
    const html = readFileSync(new URL('../src/app.html', import.meta.url), 'utf8');
    const controller = readFileSync(new URL('../src/lib/theme.svelte.ts', import.meta.url), 'utf8');
    for (const font of FONTS) {
      assert.ok(css.includes(`:root[data-font="${font}"] {`), `missing CSS for ${font}`);
      assert.ok(html.includes(`'${font}'`), `missing no-flash allowlist entry for ${font}`);
    }
    assert.match(css, /--font-sans:\s*var\(--app-font\)/);
    assert.match(html, /fonts\.googleapis\.com\/css2/);
    assert.match(html, /agent\.theme\.font/);
    assert.match(controller, /root\.dataset\.font = this\.font/);
    assert.match(controller, /FONT_STORAGE_KEY/);
  });
});
