import { describe, expect, it } from 'vitest';
import {
  confirmMismatch,
  DEFAULT_PASSWORD_POLICY,
  newPasswordIssue,
  passwordLength,
} from './password';

const policy = { min_length: 4, max_length: 128 };

describe('passwordLength', () => {
  it('counts characters, not UTF-16 units', () => {
    expect(passwordLength('abc')).toBe(3);
    expect(passwordLength('密码')).toBe(2);
    expect(passwordLength('😀😀')).toBe(2);
  });
});

describe('newPasswordIssue', () => {
  it('flags passwords shorter than the policy', () => {
    expect(newPasswordIssue('abc', 'old', policy)).toBe('tooShort');
    expect(newPasswordIssue('😀😀😀', 'old', policy)).toBe('tooShort');
    expect(newPasswordIssue('😀😀😀😀', 'old', policy)).toBeNull();
  });

  it('flags a new password equal to the current one', () => {
    expect(newPasswordIssue('same-pass', 'same-pass', policy)).toBe('unchanged');
  });

  it('leaves empty input to the required check', () => {
    expect(newPasswordIssue('', '', policy)).toBeNull();
  });

  it('defaults to the backend policy', () => {
    expect(DEFAULT_PASSWORD_POLICY).toEqual({ min_length: 15, max_length: 128 });
    expect(newPasswordIssue('a'.repeat(14), '', DEFAULT_PASSWORD_POLICY)).toBe('tooShort');
  });
});

describe('confirmMismatch', () => {
  it('only reports a filled-in, different confirmation', () => {
    expect(confirmMismatch('abcd', '')).toBe(false);
    expect(confirmMismatch('abcd', 'abcd')).toBe(false);
    expect(confirmMismatch('abcd', 'abce')).toBe(true);
  });
});
