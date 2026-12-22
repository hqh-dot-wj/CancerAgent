import { describe, expect, it } from 'vitest';
import { emptyHeader, headersIssue, headersOf, sanitizeHeaderName } from './headers';

const row = (name: string, value: string) => ({ name, value });

describe('headers', () => {
  it('keeps only the characters HTTP allows in a header name', () => {
    expect(sanitizeHeaderName('X-Api-Key')).toBe('X-Api-Key');
    expect(sanitizeHeaderName('X Api: Key')).toBe('XApiKey');
    expect(sanitizeHeaderName('令牌Token_1')).toBe('Token_1');
  });

  it('requires a header only when asked, and ignores blank rows', () => {
    expect(headersIssue([], false)).toBe('');
    expect(headersIssue([emptyHeader()], false)).toBe('');
    expect(headersIssue([], true)).toBe('required');
    expect(headersIssue([row(' ', ' ')], true)).toBe('required');
    expect(headersIssue([row('X-Key', 'v')], true)).toBe('');
  });

  it('flags half-filled rows and names repeated in any case', () => {
    expect(headersIssue([row('X-Key', '')], false)).toBe('incomplete');
    expect(headersIssue([row('', 'secret')], true)).toBe('incomplete');
    expect(headersIssue([row('X-Key', 'a'), row('x-key', 'b')], false)).toBe('duplicate');
  });

  it('sends the filled rows trimmed, and nothing when there are none', () => {
    expect(headersOf([row(' X-Key ', ' s1 '), emptyHeader(), row('X-Team', 'kb')])).toEqual({
      'X-Key': 's1',
      'X-Team': 'kb',
    });
    expect(headersOf([emptyHeader()])).toBeUndefined();
  });
});
