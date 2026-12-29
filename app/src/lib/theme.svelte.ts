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
    this.media = window.matchMedia(DARK_QUERY);
    this.systemDark = this.media.matches;
    this.apply();

    const onMediaChange = (event: MediaQueryListEvent) => {
      this.systemDark = event.matches;
      this.apply();
    };
    const onStorage = (event: StorageEvent) => {
      if (event.key !== THEME_STORAGE_KEY && event.key !== PALETTE_STORAGE_KEY && event.key !== LEGACY_PALETTE_STORAGE_KEY && event.key !== null) return;
      this.preference = readStoredPreference();
      this.palette = this.readPalette();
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

  setPreference(next: ThemePreference) {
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

  private readPalette(): Palette {
    try {
      return normalizePalette(localStorage.getItem(PALETTE_STORAGE_KEY) ?? localStorage.getItem(LEGACY_PALETTE_STORAGE_KEY));
    } catch {
      return 'claude';
    }
  }

  private apply() {
    if (typeof document === 'undefined') return;
    const dark = this.resolved === 'dark';
    const root = document.documentElement;
    root.dataset.palette = this.palette;
    root.classList.toggle('dark', dark);
    root.style.colorScheme = dark ? 'dark' : 'light';
    document
      .querySelector('meta[name="theme-color"]')
      ?.setAttribute('content', getComputedStyle(root).getPropertyValue('--background').trim());
  }
}

export const theme = new ThemeController();
