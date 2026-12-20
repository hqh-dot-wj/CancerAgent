import { describe, expect, it } from 'vitest';
import { ResourceLevel, can, hasPermission } from './index';

describe('ResourceLevel', () => {
  it('matches backend Level values', () => {
    expect([
      ResourceLevel.View,
      ResourceLevel.Use,
      ResourceLevel.Edit,
      ResourceLevel.Manage,
      ResourceLevel.Owner,
    ]).toEqual([1, 2, 3, 4, 5]);
  });

  it('supports ordering comparisons', () => {
    expect(ResourceLevel.Manage > ResourceLevel.Edit).toBe(true);
  });
});

describe('can', () => {
  it('checks the action list returned by the backend', () => {
    expect(can(['view', 'edit'], 'edit')).toBe(true);
    expect(can(['view'], 'edit')).toBe(false);
  });

  it('denies when actions are missing', () => {
    expect(can(undefined, 'view')).toBe(false);
    expect(can(null, 'view')).toBe(false);
    expect(can([], 'view')).toBe(false);
  });
});

describe('hasPermission', () => {
  it('accepts arrays and sets', () => {
    expect(hasPermission(['iam.user.read'], 'iam.user.read')).toBe(true);
    expect(hasPermission(new Set(['iam.user.read']), 'iam.user.read')).toBe(true);
    expect(hasPermission(['iam.user.read'], 'iam.user.create')).toBe(false);
    expect(hasPermission(new Set<string>(), 'iam.user.read')).toBe(false);
  });

  it('denies when permissions are missing', () => {
    expect(hasPermission(undefined, 'iam.user.read')).toBe(false);
    expect(hasPermission(null, 'iam.user.read')).toBe(false);
  });

  it('does not treat prefixes as matches', () => {
    expect(hasPermission(['iam.user'], 'iam.user.read')).toBe(false);
    expect(hasPermission(['iam.user.read'], 'iam.user')).toBe(false);
  });
});
