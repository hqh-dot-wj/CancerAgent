import { describe, expect, it } from 'vitest';
import type { GrantLevel } from '@/api/grants';
import type { SubjectRef } from '@/components/iam';
import {
  addRisks,
  grantExclusions,
  joinSentences,
  levelChangeRisks,
  levelOptions,
  lowestLevel,
  removeRisks,
} from './rules';

const ME = 'u-me';

function subject(subject_type: SubjectRef['subject_type'], subject_id: string) {
  return { subject_type, subject_id, name: subject_id, detail: null };
}

function row(type: SubjectRef['subject_type'], id: string, level: GrantLevel) {
  return { subject: subject(type, id), level };
}

const everyone = row('everyone', '*', 1);
const myRow = row('user', ME, 4);
const otherUser = row('user', 'u-2', 3);
const group = row('group', 'g-1', 3);

describe('addRisks', () => {
  it('asks to confirm only when granting to everyone', () => {
    expect(addRisks(subject('everyone', '*'), 2)).toEqual([{ key: 'everyoneGets', level: 2 }]);
    expect(addRisks(subject('user', 'u-2'), 3)).toEqual([]);
    expect(addRisks(subject('group', 'g-1'), 3)).toEqual([]);
  });
});

describe('levelChangeRisks', () => {
  it('always confirms changes to the everyone row', () => {
    expect(levelChangeRisks(everyone, 3, ME)).toEqual([{ key: 'everyoneGets', level: 3 }]);
    expect(levelChangeRisks({ ...everyone, level: 3 }, 1, ME)).toEqual([
      { key: 'everyoneGets', level: 1 },
      { key: 'selfMayLose' },
    ]);
  });

  it('warns when downgrading my own row or a department', () => {
    expect(levelChangeRisks(myRow, 2, ME)).toEqual([{ key: 'selfMayLose' }]);
    expect(levelChangeRisks(group, 1, ME)).toEqual([{ key: 'groupMayLose' }]);
  });

  it('does not ask for upgrades or for other people', () => {
    expect(levelChangeRisks({ ...myRow, level: 2 }, 3, ME)).toEqual([]);
    expect(levelChangeRisks(group, 4, ME)).toEqual([]);
    expect(levelChangeRisks(otherUser, 1, ME)).toEqual([]);
  });

  it('cannot tell who I am before the session loads, so treats users as others', () => {
    expect(levelChangeRisks(myRow, 2, undefined)).toEqual([]);
  });
});

describe('removeRisks', () => {
  it('says who loses the grant', () => {
    expect(removeRisks(otherUser, ME)).toEqual([{ key: 'subjectLoses', level: 3 }]);
  });

  it('adds the self warning for departments and everyone', () => {
    expect(removeRisks(group, ME)).toEqual([
      { key: 'subjectLoses', level: 3 },
      { key: 'groupMayLose' },
    ]);
    expect(removeRisks(everyone, ME)).toEqual([
      { key: 'everyoneLoses', level: 1 },
      { key: 'selfMayLose' },
    ]);
  });

  it('only warns about myself when removing my own row', () => {
    expect(removeRisks(myRow, ME)).toEqual([{ key: 'selfMayLose' }]);
  });
});

describe('joinSentences', () => {
  it('joins Chinese sentences directly and others with a space', () => {
    expect(joinSentences(['将移除张三的权限。', '你可能失去访问。'])).toBe(
      '将移除张三的权限。你可能失去访问。',
    );
    expect(joinSentences(['Access is removed.', 'You may lose access.'])).toBe(
      'Access is removed. You may lose access.',
    );
    expect(joinSentences([])).toBe('');
  });
});

describe('levelOptions', () => {
  it('lists the grantable levels from low to high', () => {
    expect(levelOptions([3, 1, 2], 2)).toEqual([
      { value: 1, disabled: false },
      { value: 2, disabled: false },
      { value: 3, disabled: false },
    ]);
  });

  it('keeps showing a current level outside the grantable ones', () => {
    // 「管理」级被授权人只能授 1–3，但自己那一行是 4，可以往下调
    expect(levelOptions([1, 2, 3], 4)).toEqual([
      { value: 1, disabled: false },
      { value: 2, disabled: false },
      { value: 3, disabled: false },
      { value: 4, disabled: true },
    ]);
    expect(levelOptions([], 3)).toEqual([{ value: 3, disabled: true }]);
    expect(levelOptions([1, 2], undefined)).toHaveLength(2);
  });

  it('defaults new grants to the lowest level', () => {
    expect(lowestLevel([3, 1, 4])).toBe(1);
    expect(lowestLevel([])).toBeUndefined();
  });
});

describe('grantExclusions', () => {
  it('excludes subjects that already have grants and the owner', () => {
    expect(
      grantExclusions({
        items: [{ ...everyone, granted_at: '', granted_by: null, editable: true, removable: true }],
        owner: { id: 'u-owner', username: 'owner', display_name: 'Owner' },
      }),
    ).toEqual([
      { subject_type: 'everyone', subject_id: '*' },
      { subject_type: 'user', subject_id: 'u-owner' },
    ]);
    expect(grantExclusions({ items: [], owner: null })).toEqual([]);
  });
});
