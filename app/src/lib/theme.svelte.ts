import {
  FONT_SIZE_STORAGE_KEY,
  FONT_STORAGE_KEY,
  normalizeFont,
  normalizeFontSize,
  type FontPreset,
  type FontSize
} from './font';
import { LEGACY_PALETTE_STORAGE_KEY, PALETTE_STORAGE_KEY, normalizePalette, type Palette } from './palette';

export type ThemePreference = 'system' | 'light' | 'dark';
export type ResolvedTheme = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'agent.theme';
const DARK_QUERY = '(prefers-color-scheme: dark)';

function normalize(value: string | null | undefined): ThemePreference {
  return value === 'light' || value === 'dark' ? value : 'system';
}

function readStoredPreference(): ThemePreference {
  try {
    return normalize(localStorage.getItem(THEME_STORAGE_KEY));
  } catch {
    return 'system';
  }
}

class ThemeController {
  preference = $state<ThemePreference>('system');
  palette = $state<Palette>('claude');
  font = $state<FontPreset>('jetbrains-mono');
  fontSize = $state<FontSize>('default');
  systemDark = $state(false);
  resolved = $derived<ResolvedTheme>(
    this.preference === 'system' ? (this.systemDark ? 'dark' : 'light') : this.preference
  );

  private media: MediaQueryList | null = null;
  private initialized = false;

  init(): () => void {
    if (typeof window === 'undefined' || this.initialized) return () => {};
    this.initialized = true;

    this.preference = readStoredPreference();
    this.palette = this.readPalette();
    this.font = this.readFont();
    this.fontSize = this.readFontSize();
    this.media = window.matchMedia(DARK_QUERY);
    this.systemDark = this.media.matches;
    this.apply();

    const onMediaChange = (event: MediaQueryListEvent) => {
      this.systemDark = event.matches;
      this.apply();
    };
    const onStorage = (event: StorageEvent) => {
      if (
        event.key !== THEME_STORAGE_KEY &&
        event.key !== PALETTE_STORAGE_KEY &&
        event.key !== LEGACY_PALETTE_STORAGE_KEY &&
        event.key !== FONT_STORAGE_KEY &&
        event.key !== FONT_SIZE_STORAGE_KEY &&
        event.key !== null
      ) return;
      this.preference = readStoredPreference();
      this.palette = this.readPalette();
      this.font = this.readFont();
      this.fontSize = this.readFontSize();
      this.apply();
    };

    this.media.addEventListener('change', onMediaChange);
    window.addEventListener('storage', onStorage);

    return () => {
      this.media?.removeEventListener('change', onMediaChange);
      window.removeEventListener('storage', onStorage);
      this.initialized = false;
    };
  }

  setPreference(next: string) {
    this.preference = normalize(next);
    try {
      localStorage.setItem(THEME_STORAGE_KEY, this.preference);
    } catch {
      // Storage can be unavailable (private mode); the choice still applies for this session.
    }
    this.apply();
  }

  setPalette(value: string) {
    this.palette = normalizePalette(value);
    try {
      localStorage.setItem(PALETTE_STORAGE_KEY, this.palette);
    } catch {
      // Storage can be unavailable; the choice still applies for this session.
    }
    this.apply();
  }

  setFont(value: string) {
    this.font = normalizeFont(value);
    try {
      localStorage.setItem(FONT_STORAGE_KEY, this.font);
    } catch {
      // Storage can be unavailable; the choice still applies for this session.
    }
    this.apply();
  }

  setFontSize(value: string) {
    this.fontSize = normalizeFontSize(value);
    try {
      localStorage.setItem(FONT_SIZE_STORAGE_KEY, this.fontSize);
    } catch {
      // Storage can be unavailable; the choice still applies for this session.
    }
    this.apply();
  }

  private readFontSize(): FontSize {
    try {
      return normalizeFontSize(localStorage.getItem(FONT_SIZE_STORAGE_KEY));
    } catch {
      return 'default';
    }
  }

  private readPalette(): Palette {
    try {
      return normalizePalette(localStorage.getItem(PALETTE_STORAGE_KEY) ?? localStorage.getItem(LEGACY_PALETTE_STORAGE_KEY));
    } catch {
      return 'claude';
    }
  }

  private readFont(): FontPreset {
    try {
      return normalizeFont(localStorage.getItem(FONT_STORAGE_KEY));
    } catch {
      return 'jetbrains-mono';
    }
  }

  private apply() {
    if (typeof document === 'undefined') return;
    const dark = this.resolved === 'dark';
    const root = document.documentElement;
    root.dataset.palette = this.palette;
    root.dataset.font = this.font;
    root.dataset.fontSize = this.fontSize;
    root.classList.toggle('dark', dark);
    root.style.colorScheme = dark ? 'dark' : 'light';
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute('content', getComputedStyle(root).getPropertyValue('--background').trim());
  }
}

export const theme = new ThemeController();
