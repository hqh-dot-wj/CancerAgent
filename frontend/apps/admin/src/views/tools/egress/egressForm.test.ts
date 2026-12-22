import { describe, expect, it } from 'vitest';
import { rule } from '../fixtures';
import {
  createPayload,
  egressFormOf,
  emptyEgressForm,
  hostIssue,
  normalizePathPrefix,
  updatePatch,
  wildcardExamples,
} from './egressForm';

describe('egressForm', () => {
  it('only allows a leading wildcard with at least two labels after it', () => {
    expect(hostIssue('api.example.com')).toBe('');
    expect(hostIssue('*.example.com')).toBe('');
    expect(hostIssue('*.com')).toBe('通配符后面至少要有两级');
    expect(hostIssue('*.')).toBe('通配符后面至少要有两级');
    expect(hostIssue('api.*.com')).toBe('通配符只能写在最前面');
    expect(hostIssue('*.*.example.com')).toBe('通配符只能写在最前面');
    expect(hostIssue('*example.com')).toBe('通配符只能写在最前面');
  });

  it('lists hosts a wildcard matches and misses', () => {
    expect(wildcardExamples('*.Example.com')).toEqual({
      matches: ['api.example.com', 'www.example.com'],
      misses: ['example.com', 'a.api.example.com'],
    });
    expect(wildcardExamples('api.example.com')).toBeUndefined();
    expect(wildcardExamples('*.com')).toBeUndefined();
  });

  it('normalizes the path prefix', () => {
    expect(normalizePathPrefix('')).toBe('/');
    expect(normalizePathPrefix(' v1 ')).toBe('/v1');
    expect(normalizePathPrefix('/v1/')).toBe('/v1/');
  });

  it('leaves the port out of a new rule when blank', () => {
    const form = { ...emptyEgressForm(), host: ' API.example.com ', note: ' 天气 ' };
    expect(createPayload(form)).toEqual({
      scheme: 'https',
      host: 'api.example.com',
      path_prefix: '/',
      note: '天气',
      enabled: true,
    });
    expect(createPayload({ ...form, port: 8443 }).port).toBe(8443);
    expect(createPayload({ ...form, port: null })).not.toHaveProperty('port');
  });

  it('shows the default port as blank when editing', () => {
    expect(egressFormOf(rule('r1')).port).toBeUndefined();
    expect(egressFormOf(rule('r1', { port: 8443 })).port).toBe(8443);
    expect(egressFormOf(rule('r1', { scheme: 'http', port: 80 })).port).toBeUndefined();
  });

  it('patches only what changed, comparing the effective port', () => {
    const saved = rule('r1', { host: 'api.example.com', note: '天气' });
    const form = egressFormOf(saved);
    expect(updatePatch(form, saved)).toEqual({});
    expect(updatePatch({ ...form, scheme: 'http' }, saved)).toEqual({ scheme: 'http', port: null });
    expect(updatePatch({ ...form, port: 443 }, saved)).toEqual({});
    expect(updatePatch({ ...form, note: '' }, saved)).toEqual({ note: null });
    expect(updatePatch({ ...form, pathPrefix: 'v2', enabled: false }, saved)).toEqual({
      path_prefix: '/v2',
      enabled: false,
    });
    const custom = rule('r2', { port: 8443 });
    expect(updatePatch({ ...egressFormOf(custom), port: undefined }, custom)).toEqual({
      port: null,
    });
  });
});
