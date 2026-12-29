import { readFile } from 'node:fs/promises';
import { join } from 'node:path';
import { json } from '@sveltejs/kit';
import type { RequestHandler } from './$types';
import { WORKSPACE_DIR } from '$lib/server/artifacts';
import { discoverSkills } from '$lib/server/agent/discovery';

// Full SKILL.md bodies are read on demand for the Skills drawer, not injected
// into every model turn (discovery still reads only frontmatter).
const MAX_SKILL_BYTES = 256 * 1024;

export const GET: RequestHandler = async () => {
  const discovered = await discoverSkills(join(WORKSPACE_DIR, 'skills'));
  const skills = await Promise.all(
    discovered.map(async (skill) => ({
      ...skill,
      body: (await readFile(skill.path, 'utf8').catch(() => '')).slice(0, MAX_SKILL_BYTES)
    }))
  );
  return json({ skills });
};
