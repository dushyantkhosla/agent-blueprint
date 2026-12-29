import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import { applySkillMention, filterSkillMentions, findMention } from '../src/lib/skill-mention.ts';

describe('skill mention autocomplete', () => {
  it('finds an @token at the caret and ignores emails or unfinished context', () => {
    assert.deepEqual(findMention('use the @po skill', 11), { start: 8, end: 11, query: 'po' });
    assert.deepEqual(findMention('@', 1), { start: 0, end: 1, query: '' });
    assert.deepEqual(findMention('use @po then', 7), { start: 4, end: 7, query: 'po' });
    assert.equal(findMention('mail me@example.com', 12), null);
    assert.equal(findMention('plain text', 10), null);
  });

  it('ranks name prefixes ahead of substring and description matches', () => {
    const skills = [
      { name: 'summarize-yt', description: 'Summarize YouTube videos' },
      { name: 'review', description: 'Review code like ponytail' },
      { name: 'ponytail', description: 'Lazy senior dev mode' },
      { name: 'example-skill', description: 'Example' }
    ];
    assert.deepEqual(filterSkillMentions(skills, 'po').map((skill) => skill.name), ['ponytail', 'review']);
    assert.deepEqual(filterSkillMentions(skills, 'REV').map((skill) => skill.name), ['review']);
    assert.deepEqual(filterSkillMentions(skills, '').map((skill) => skill.name), [
      'summarize-yt',
      'review',
      'ponytail',
      'example-skill'
    ]);
  });

  it('completes the token in place and appends a space only at the end', () => {
    const inline = findMention('use the @po skill to review abc.py', 11)!;
    assert.deepEqual(applySkillMention('use the @po skill to review abc.py', inline, 'ponytail'), {
      value: 'use the @ponytail skill to review abc.py',
      caret: 17
    });

    const atEnd = findMention('@po', 3)!;
    assert.deepEqual(applySkillMention('@po', atEnd, 'ponytail'), {
      value: '@ponytail ',
      caret: 10
    });
  });
});
