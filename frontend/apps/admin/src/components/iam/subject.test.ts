import { describe, expect, it } from 'vitest';
import type { SubjectOut } from '@/api/directory';
import {
  EVERYONE_ID,
  everyoneMatches,
  everyoneSubject,
  mergeSubjectOptions,
  sameSubject,
  searchTypeOf,
  subjectKey,
  subjectsFromValue,
  userBriefSubject,
} from './subject';

const alice: SubjectOut = {
  subject_type: 'user',
  subject_id: 'u1',
  name: '爱丽丝',
  detail: 'alice',
};
const bob: SubjectOut = { subject_type: 'user', subject_id: 'u2', name: '鲍勃', detail: 'bob' };
const platform: SubjectOut = {
  subject_type: 'group',
  subject_id: 'u1',
  name: '平台部',
  detail: '研发中心',
};

describe('subjectKey', () => {
  it('tells a user and a group with the same id apart', () => {
    expect(subjectKey(alice)).not.toBe(subjectKey(platform));
    expect(sameSubject(alice, { subject_type: 'user', subject_id: 'u1' })).toBe(true);
    expect(sameSubject(alice, platform)).toBe(false);
  });
});

describe('everyone', () => {
  it('uses the fixed id and no detail', () => {
    expect(everyoneSubject('全员')).toEqual({
      subject_type: 'everyone',
      subject_id: EVERYONE_ID,
      name: '全员',
      detail: null,
    });
  });

  it('shows up for an empty keyword or a keyword inside its name', () => {
    expect(everyoneMatches('全员', '')).toBe(true);
    expect(everyoneMatches('全员', ' 全 ')).toBe(true);
    expect(everyoneMatches('Everyone', 'every')).toBe(true);
    expect(everyoneMatches('全员', '平台')).toBe(false);
  });
});

describe('userBriefSubject', () => {
  it('shows the display name with the username as detail', () => {
    expect(userBriefSubject({ id: 'u1', username: 'alice', display_name: '爱丽丝' })).toEqual(
      alice,
    );
  });
});

describe('searchTypeOf', () => {
  it('filters on the server only when one type is wanted', () => {
    expect(searchTypeOf(['user'])).toBe('user');
    expect(searchTypeOf(['group'])).toBe('group');
    expect(searchTypeOf(['user', 'group'])).toBeUndefined();
  });
});

describe('mergeSubjectOptions', () => {
  it('puts everyone first, drops excluded and duplicate subjects', () => {
    const everyone = everyoneSubject('全员');
    const options = mergeSubjectOptions({
      found: [alice, bob, alice, platform],
      selected: [],
      excluded: new Set([subjectKey(bob)]),
      everyone,
    });
    expect(options).toEqual([everyone, alice, platform]);
  });

  it('keeps selected subjects that the latest search did not return', () => {
    const options = mergeSubjectOptions({
      found: [bob],
      selected: [alice, bob],
      excluded: new Set(),
    });
    expect(options).toEqual([bob, alice]);
  });

  it('keeps a selected subject even if it becomes excluded', () => {
    const options = mergeSubjectOptions({
      found: [alice],
      selected: [alice],
      excluded: new Set([subjectKey(alice)]),
    });
    expect(options).toEqual([alice]);
  });
});

describe('subjectsFromValue', () => {
  const options = [alice, bob, platform];

  it('maps single and multiple select values back to subjects', () => {
    expect(subjectsFromValue(subjectKey(bob), options)).toEqual([bob]);
    expect(subjectsFromValue([subjectKey(platform), subjectKey(alice)], options)).toEqual([
      platform,
      alice,
    ]);
  });

  it('treats a cleared select as nothing selected and drops unknown keys', () => {
    expect(subjectsFromValue('', options)).toEqual([]);
    expect(subjectsFromValue(undefined, options)).toEqual([]);
    expect(subjectsFromValue(null, options)).toEqual([]);
    expect(subjectsFromValue(['user:missing', subjectKey(alice)], options)).toEqual([alice]);
  });
});
