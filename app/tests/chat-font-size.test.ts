import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { FONT_SIZE_OPTIONS, FONT_SIZES, normalizeFontSize } from '../src/lib/font.ts';

describe('app font size presets', () => {
  it('accepts each font size and falls back safely for missing or unknown values', () => {
    assert.deepEqual(FONT_SIZES, ['small', 'default', 'large', 'extra-large']);
    for (const size of FONT_SIZES) assert.equal(normalizeFontSize(size), size);
    assert.equal(normalizeFontSize(null), 'default');
    assert.equal(normalizeFontSize('invalid'), 'default');
    assert.equal(FONT_SIZE_OPTIONS.length, FONT_SIZES.length);
  });

  it('drives all rem-based sizing from one root font-size variable', () => {
    const css = readFileSync(new URL('../src/app.css', import.meta.url), 'utf8');
    assert.match(css, /html\s*\{\s*font-size:\s*var\(--app-font-size\);/);
    for (const size of FONT_SIZES) {
      assert.ok(css.includes(`:root[data-font-size="${size}"] {`), `missing CSS for ${size}`);
    }
    assert.doesNotMatch(css, /\.claude-prose \.markdown\s*\{[^}]*font-size/);
  });

  it('applies data-font-size globally without flash and keeps storage in sync', () => {
    const html = readFileSync(new URL('../src/app.html', import.meta.url), 'utf8');
    const controller = readFileSync(new URL('../src/lib/theme.svelte.ts', import.meta.url), 'utf8');
    assert.match(html, /data-font-size="default"/);
    assert.match(html, /agent\.theme\.fontSize/);
    for (const size of FONT_SIZES) {
      assert.ok(html.includes(`'${size}'`), `missing no-flash allowlist entry for ${size}`);
    }
    assert.match(controller, /root\.dataset\.fontSize = this\.fontSize/);
    assert.match(controller, /FONT_SIZE_STORAGE_KEY/);
  });

  it('exposes a Font size selector in chat Settings', () => {
    const page = readFileSync(new URL('../src/routes/chat/+page.svelte', import.meta.url), 'utf8');
    assert.match(page, /FONT_SIZE_OPTIONS/);
    assert.match(page, /<Select\.Root type="single" items=\{fontSizeOptions\} value=\{theme\.fontSize\}/);
    assert.match(page, /aria-label="Font size"/);
    assert.doesNotMatch(page, /text-\[15px\]/);
  });
});
