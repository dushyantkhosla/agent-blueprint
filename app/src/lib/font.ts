export const FONTS = [
  'jetbrains-mono',
  'fira-code',
  'google-sans-code',
  'dm-mono',
  'geist-mono'
] as const;
export type FontPreset = (typeof FONTS)[number];
export const FONT_STORAGE_KEY = 'agent.theme.font';

export function normalizeFont(value: string | null | undefined): FontPreset {
  return FONTS.find((font) => font === value) ?? 'jetbrains-mono';
}

export const FONT_SIZES = ['small', 'default', 'large', 'extra-large'] as const;
export type FontSize = (typeof FONT_SIZES)[number];
export const FONT_SIZE_STORAGE_KEY = 'agent.theme.fontSize';
export const FONT_SIZE_OPTIONS: Array<{ value: FontSize; label: string }> = [
  { value: 'small', label: 'Small (14px)' },
  { value: 'default', label: 'Default (15px)' },
  { value: 'large', label: 'Large (16px)' },
  { value: 'extra-large', label: 'Extra large (18px)' }
];

export function normalizeFontSize(value: string | null | undefined): FontSize {
  return FONT_SIZES.find((size) => size === value) ?? 'default';
}
