export type SlashCommand = {
  name: string;
  description: string;
};

export const SLASH_COMMANDS: readonly SlashCommand[] = [
  { name: 'new', description: 'Start a new conversation' },
  { name: 'compact', description: "Compact this conversation's live context now" },
  { name: 'stop', description: 'Stop the running turn' },
  { name: 'model', description: 'Open the model picker' },
  { name: 'help', description: 'Show this command list' }
];

/** Popup query while the whole draft is a slash-command token. */
export function findSlashQuery(text: string): { query: string } | null {
  if (!text.startsWith('/') || /\s/.test(text)) return null;
  const query = text.slice(1);
  return /^[A-Za-z0-9_-]*$/.test(query) ? { query } : null;
}

export function filterSlashCommands(
  query: string,
  commands: readonly SlashCommand[] = SLASH_COMMANDS
): SlashCommand[] {
  const q = query.trim().toLowerCase();
  if (!q) return [...commands];
  const ranked: Array<{ command: SlashCommand; rank: number; index: number }> = [];
  for (const [index, command] of commands.entries()) {
    const name = command.name.toLowerCase();
    let rank: number;
    if (name.startsWith(q)) rank = 0;
    else if (name.includes(q)) rank = 1;
    else continue;
    ranked.push({ command, rank, index });
  }
  ranked.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return ranked.map(({ command }) => command);
}

/** Parse an exact command; leading whitespace prevents a match and lets a literal slash through. */
export function parseSlashCommand(text: string): { name: string; args: string } | null {
  if (!text.startsWith('/')) return null;
  const trimmed = text.trimEnd();
  const firstSpace = trimmed.search(/\s/);
  const head = firstSpace === -1 ? trimmed : trimmed.slice(0, firstSpace);
  if (!/^\/[A-Za-z0-9_-]+$/.test(head)) return null;
  const args = firstSpace === -1 ? '' : trimmed.slice(firstSpace).trim();
  return { name: head.slice(1), args };
}
