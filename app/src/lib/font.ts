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
