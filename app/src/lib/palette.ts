export const PALETTES = ['catppuccin', 'claude', 'neo-brutalism', 'starry-night', 'soft-pop'] as const;
export type Palette = (typeof PALETTES)[number];
export const PALETTE_STORAGE_KEY = 'agent.theme.palette';
export const LEGACY_PALETTE_STORAGE_KEY = 'agent.chat.palette';

export function normalizePalette(value: string | null | undefined): Palette {
  return PALETTES.find((palette) => palette === value) ?? 'claude';
}
