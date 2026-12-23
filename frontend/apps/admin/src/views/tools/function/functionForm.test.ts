import { describe, expect, it } from 'vitest';
import { functionDraft, functionVersion, INPUT_SCHEMA } from './functionFixtures';
import {
  draftFormOf,
  draftKey,
  draftPayload,
  fieldIssueOf,
  formKey,
  issueText,
  maskOperation,
  memoryOf,
  parseJsonObject,
} from './functionForm';
import { publishDiff, sideEffectDropped } from './publishDiff';

describe('draft form', () => {
  it('turns the draft into editor texts and back', () => {
    const form = draftFormOf(functionDraft({ output_schema: null }));
    expect(JSON.parse(form.input_schema)).toEqual(INPUT_SCHEMA);
    expect(form.output_schema).toBe('');
    expect(form.config_schema).toBe('{}');

    const { body, issues } = draftPayload({ ...form, description: '  说明  ', config_schema: ' ' });
    expect(issues).toEqual([]);
    expect(body).toMatchObject({
      operation: 'upper',
      description: '说明',
      input_schema: INPUT_SCHEMA,
      output_schema: null,
      config_schema: {},
      memory_mb: 256,
      side_effect: true,
    });
  });

  it('marks schema texts that are not JSON objects', () => {
    const form = draftFormOf(functionDraft());
    const { body, issues } = draftPayload({
      ...form,
      input_schema: '{"type": ',
      output_schema: '[1]',
    });
    expect(body).toBeNull();
    expect(issues).toEqual([
      { field: 'input_schema', pointer: '', message: '不是合法的 JSON' },
      { field: 'output_schema', pointer: '', message: '要是 JSON 对象' },
    ]);
    expect(parseJsonObject('', true)).toEqual({ ok: true, value: null });
  });

  it('ignores formatting and key order when looking for changes', () => {
    const draft = functionDraft();
    const form = draftFormOf(draft);
    expect(formKey(form)).toBe(draftKey(draft));
    const { required, ...rest } = INPUT_SCHEMA;
    const reordered = JSON.stringify({ required, ...rest });
    expect(formKey({ ...form, input_schema: reordered, description: ' 把文本转成大写 ' })).toBe(
      draftKey(draft),
    );
    expect(formKey({ ...form, source: `${form.source}#\n` })).not.toBe(draftKey(draft));
    expect(formKey({ ...form, input_schema: '{' })).not.toBe(draftKey(draft));
  });

  it('masks the operation name and snaps the memory tier', () => {
    expect(maskOperation('9_Get-Order Info')).toBe('getorderinfo');
    expect(maskOperation('a'.repeat(80))).toHaveLength(64);
    expect(memoryOf(512)).toBe(512);
    expect(memoryOf(300)).toBe(256);
  });
});

describe('issues', () => {
  it('splits the pointer into the field and the rest', () => {
    expect(fieldIssueOf({ path: '/input_schema/properties/text/type', message: '不支持' })).toEqual(
      { field: 'input_schema', pointer: '/properties/text/type', message: '不支持' },
    );
    expect(fieldIssueOf({ path: '/allowed_domains/2', message: '不合规' })).toEqual({
      field: 'allowed_domains',
      pointer: '/2',
      message: '不合规',
    });
    expect(fieldIssueOf({ path: '/source', message: '语法错误' })).toEqual({
      field: 'source',
      pointer: '',
      message: '语法错误',
    });
    expect(fieldIssueOf({ path: '/unknown/x', message: '？' })).toEqual({
      field: null,
      pointer: '/unknown/x',
      message: '？',
    });
  });

  it('writes the inner path before the message', () => {
    expect(issueText({ pointer: '/properties/a', message: '缺类型' })).toBe(
      '/properties/a：缺类型',
    );
    expect(issueText({ pointer: '', message: '缺类型' })).toBe('缺类型');
  });
});

describe('publishDiff', () => {
  it('lists only the fields that changed', () => {
    const current = functionVersion(2);
    const draft = functionDraft({
      description: '把文本转成大写，再去掉空白',
      allowed_domains: ['api.example.com'],
      memory_mb: 512,
      side_effect: false,
    });
    const sections = publishDiff(draft, current);
    expect(sections.map((section) => section.field)).toEqual([
      'description',
      'allowed_domains',
      'memory_mb',
      'side_effect',
    ]);
    expect(sections[2]?.lines).toEqual([
      { kind: 'removed', text: '256 MB' },
      { kind: 'added', text: '512 MB' },
    ]);
    expect(sections[3]?.lines.map((line) => line.text)).toEqual(['有', '没有']);
    expect(sideEffectDropped(draft, current)).toBe(true);
  });

  it('compares against nothing before the first release', () => {
    const draft = functionDraft();
    const fields = publishDiff(draft, null).map((section) => section.field);
    expect(fields).toContain('source');
    expect(fields).not.toContain('output_schema');
    expect(publishDiff(draft, { ...functionVersion(1), ...draft })).toEqual([]);
    expect(sideEffectDropped({ ...draft, side_effect: false }, null)).toBe(false);
  });

  it('does not count key order in schemas as a change', () => {
    const current = functionVersion(1);
    const { required, ...rest } = INPUT_SCHEMA;
    const reordered = { required, ...rest };
    expect(publishDiff(functionDraft({ input_schema: reordered }), current)).toEqual([]);
  });
});
