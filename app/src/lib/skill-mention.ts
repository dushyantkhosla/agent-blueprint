export type MentionQuery = {
  start: number;
  end: number;
  query: string;
};

export type SkillMentionCandidate = {
  name: string;
  description?: string;
};

const MENTION_CHAR = /[A-Za-z0-9_.-]/;
const MENTION_NAME = /^[A-Za-z0-9][A-Za-z0-9_.-]*$/;

/**
 * Find an `@skill` token at the caret. Emails and mid-word `@` are ignored;
 * the range covers the whole token so selecting replaces any trailing text.
 */
export function findMention(text: string, caret: number): MentionQuery | null {
  const pos = Math.max(0, Math.min(caret, text.length));
  let start = pos;
  while (start > 0 && MENTION_CHAR.test(text[start - 1]!)) start--;
  if (start === 0 || text[start - 1] !== '@') return null;
  const at = start - 1;
  if (at > 0 && !/\s/.test(text[at - 1]!)) return null;
  let end = pos;
  while (end < text.length && MENTION_CHAR.test(text[end]!)) end++;
  return { start: at, end, query: text.slice(start, pos) };
}

/** Rank name-prefix matches first, then name/description substring matches. */
export function filterSkillMentions<T extends SkillMentionCandidate>(
  skills: readonly T[],
  query: string,
  limit = 8
): T[] {
  const q = query.trim().toLowerCase();
  const candidates = skills.filter((skill) => MENTION_NAME.test(skill.name));
  if (!q) return candidates.slice(0, limit);

  const ranked: Array<{ skill: T; rank: number; index: number }> = [];
  for (const [index, skill] of candidates.entries()) {
    const name = skill.name.toLowerCase();
    let rank: number;
    if (name.startsWith(q)) rank = 0;
    else if (name.includes(q)) rank = 1;
    else if ((skill.description ?? '').toLowerCase().includes(q)) rank = 2;
    else continue;
    ranked.push({ skill, rank, index });
  }
  ranked.sort((a, b) => a.rank - b.rank || a.index - b.index);
  return ranked.slice(0, limit).map(({ skill }) => skill);
}

export function applySkillMention(
  text: string,
  mention: Pick<MentionQuery, 'start' | 'end'>,
  name: string
): { value: string; caret: number } {
  const before = text.slice(0, mention.start);
  const after = text.slice(mention.end);
  const token = `@${name}`;
  // Completing at the end of the draft leaves a space ready for the request.
  const insert = after.length === 0 ? `${token} ` : token;
  return { value: `${before}${insert}${after}`, caret: before.length + insert.length };
}
