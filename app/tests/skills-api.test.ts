// Skills discovery and the /api/skills payload used by the Chat sidebar drawer.
// Run from the repo root: node --experimental-strip-types --test app/tests/skills-api.test.ts
import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { mkdtemp, mkdir, readFile, rm, writeFile } from 'node:fs/promises';
import { tmpdir } from 'node:os';
import { join } from 'node:path';
import { readFileSync } from 'node:fs';
import { discoverSkills } from '../src/lib/server/agent/discovery.ts';

describe('skills discovery', () => {
  it('reads name and description from SKILL.md frontmatter and skips hidden or undocumented dirs', async () => {
    const dir = await mkdtemp(join(tmpdir(), 'agent-skills-'));
    try {
      await mkdir(join(dir, 'invidious-transcript'), { recursive: true });
      await writeFile(
        join(dir, 'invidious-transcript', 'SKILL.md'),
        '---\nname: invidious-transcript\ndescription: Fetch captions or audio transcripts.\n---\n\n# Usage\n...'
      );
      await mkdir(join(dir, '.hidden'), { recursive: true });
      await writeFile(join(dir, '.hidden', 'SKILL.md'), '---\nname: hidden\n---\n');
      await mkdir(join(dir, 'no-skill'), { recursive: true });

      const skills = await discoverSkills(dir);
      assert.deepEqual(skills, [
        {
          name: 'invidious-transcript',
          description: 'Fetch captions or audio transcripts.',
          path: join(dir, 'invidious-transcript', 'SKILL.md')
        }
      ]);
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });

  it('exposes full SKILL.md bodies on /api/skills without changing prompt discovery', async () => {
    const route = readFileSync(
      new URL('../src/routes/api/skills/+server.ts', import.meta.url),
      'utf8'
    );
    assert.match(route, /discoverSkills\(join\(WORKSPACE_DIR, 'skills'\)\)/);
    assert.match(route, /readFile\(skill\.path, 'utf8'\)/);
    assert.match(route, /return json\(\{ skills \}\)/);
  });
});
