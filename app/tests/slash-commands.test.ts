import { describe, it } from 'node:test';
import assert from 'node:assert/strict';
import {
  SLASH_COMMANDS,
  filterSlashCommands,
  findSlashQuery,
  parseSlashCommand
} from '../src/lib/slash-commands.ts';

describe('slash commands', () => {
  it('finds a command query only when the draft is a slash token', () => {
    assert.deepEqual(findSlashQuery('/'), { query: '' });
    assert.deepEqual(findSlashQuery('/co'), { query: 'co' });
    assert.equal(findSlashQuery('/compact now'), null);
    assert.equal(findSlashQuery(' /co'), null);
    assert.equal(findSlashQuery('hello /co'), null);
    assert.equal(findSlashQuery('/co\n'), null);
  });

  it('ranks name prefixes before substring matches', () => {
    assert.deepEqual(filterSlashCommands('co').map((command) => command.name), ['compact']);
    assert.deepEqual(filterSlashCommands('m').map((command) => command.name), ['model', 'compact']);
    assert.deepEqual(filterSlashCommands('').map((command) => command.name), SLASH_COMMANDS.map((command) => command.name));
    assert.deepEqual(filterSlashCommands('picker'), []);
  });

  it('parses exact commands and leaves unknown or escaped input alone', () => {
    assert.deepEqual(parseSlashCommand('/compact'), { name: 'compact', args: '' });
    assert.deepEqual(parseSlashCommand('/compact   '), { name: 'compact', args: '' });
    assert.deepEqual(parseSlashCommand('/help me'), { name: 'help', args: 'me' });
    assert.equal(parseSlashCommand(' /compact'), null);
    assert.equal(parseSlashCommand('/'), null);
    assert.deepEqual(parseSlashCommand('/what now'), { name: 'what', args: 'now' });
  });
});
