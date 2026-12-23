import { describe, expect, it } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { CONFIG_SCHEMA, functionConfig } from '@/views/tools/function/functionFixtures';
import {
  aliasValid,
  BINDING_ALIAS_MAX_LENGTH,
  bindingConfigItems,
  bindingFormOf,
  bindingFormReady,
  bindingRows,
  confirmLevel,
  createPayload,
  credentialShape,
  emptyBindingForm,
  ENABLED_OPERATIONS_MAX,
  isSkill,
  maskAlias,
  modelCapabilityFor,
  operationRows,
  operationStatusKey,
  scriptRows,
  SECRET_MAX_LENGTH,
  TOOL_BINDING_IDS_MAX,
  TOOL_SEARCH_MAX_LENGTH,
  updatePayload,
} from './bindingForm';
import { binding, bindingOperation, toolOperation, usableTool } from './bindingsTesting';
import {
  CREDENTIAL_NAME_MAX_LENGTH,
  credentialErrors,
  credentialFormFilled,
  credentialFormOf,
  createCredentialPayload,
  editCredentialPayload,
  emptyCredentialForm,
  HEADER_NAME_MAX_LENGTH,
  ORIGIN_MAX_LENGTH,
  normalizeOrigin,
  originChanged,
  originValid,
  rotateCredentialPayload,
} from './credentialForm';

interface Bounds {
  maxItems?: number;
  maxLength?: number;
  pattern?: string;
  anyOf?: Bounds[];
}
interface Parameter {
  name: string;
  schema: Bounds;
}
const spec = JSON.parse(openapiText) as {
  components: { schemas: Record<string, { properties: Record<string, Bounds> }> };
  paths: Record<string, { get: { parameters: Parameter[] } }>;
};
const schemas = spec.components.schemas;

const PER_BINDING_BEARER = usableTool('t1', {
  credential_mode: 'per_binding',
  auth_kind: 'bearer',
});
const PER_BINDING_HEADERS = usableTool('t2', {
  credential_mode: 'per_binding',
  auth_kind: 'headers',
  auth_header_names: ['X-Key', 'X-Secret'],
});

/** 属性的取值范围；可空的（anyOf 里带 null）取非空的那一支 */
function boundsOf(schema: string, property: string): Bounds {
  const bounds = schemas[schema]?.properties[property] ?? {};
  return bounds.anyOf?.find((item) => item.maxLength || item.pattern) ?? bounds;
}

function queryBounds(path: string, name: string): Bounds {
  const parameter = spec.paths[path]?.get.parameters.find((item) => item.name === name);
  const bounds = parameter?.schema ?? {};
  return bounds.anyOf?.find((item) => item.maxLength) ?? bounds;
}

describe('binding form', () => {
  it('bounds match the API schemas', () => {
    expect(boundsOf('ToolBindingCreateIn', 'enabled_operations').maxItems).toBe(
      ENABLED_OPERATIONS_MAX,
    );
    expect(boundsOf('AgentConfig', 'tool_binding_ids').maxItems).toBe(TOOL_BINDING_IDS_MAX);
    expect(boundsOf('BearerSecretIn', 'token').maxLength).toBe(SECRET_MAX_LENGTH);
    expect(queryBounds('/api/admin/v1/tools', 'q').maxLength).toBe(TOOL_SEARCH_MAX_LENGTH);
  });

  it('the alias check agrees with the schema pattern', () => {
    const pattern = new RegExp(boundsOf('ToolBindingCreateIn', 'alias').pattern ?? '');
    const samples = [
      'a',
      'orders',
      'orders_2',
      'orders_',
      '_a',
      'a'.repeat(BINDING_ALIAS_MAX_LENGTH),
    ];
    expect(samples.map((alias) => aliasValid(alias))).toEqual(
      samples.map((alias) => pattern.test(alias)),
    );
    expect(pattern.test('a'.repeat(BINDING_ALIAS_MAX_LENGTH + 1))).toBe(false);
  });

  it('masks and checks the alias like the backend', () => {
    expect(maskAlias('9 Orders-API_v2!')).toBe('ordersapi_v2');
    expect(maskAlias('a'.repeat(BINDING_ALIAS_MAX_LENGTH + 2))).toHaveLength(
      BINDING_ALIAS_MAX_LENGTH,
    );
    expect(aliasValid('')).toBe(true);
    expect(aliasValid('orders_2')).toBe(true);
    expect(aliasValid('orders_')).toBe(false);
  });

  it('asks for a credential only for per-binding tools', () => {
    expect(credentialShape(usableTool('t0'))).toBeNull();
    expect(credentialShape(PER_BINDING_BEARER)).toEqual({ kind: 'token' });
    expect(credentialShape(PER_BINDING_HEADERS)).toEqual({
      kind: 'headers',
      names: ['X-Key', 'X-Secret'],
    });
  });

  it('is ready once a tool, operations and the credential are there', () => {
    const form = { ...emptyBindingForm(), tool: PER_BINDING_HEADERS, operations: ['run'] };
    expect(bindingFormReady(form, false)).toBe(false);
    form.credential = { token: '', headers: { 'X-Key': 'k', 'X-Secret': 's' } };
    expect(bindingFormReady(form, false)).toBe(true);
    expect(bindingFormReady({ ...form, operations: [] }, false)).toBe(false);
  });

  it('builds the create payload with the alias and the credential', () => {
    const form = {
      ...emptyBindingForm(),
      tool: PER_BINDING_BEARER,
      operations: ['run'],
      alias: 'orders',
      requireConfirmation: true,
      credential: { token: 'sk-1', headers: {} },
    };
    expect(createPayload(form)).toEqual({
      tool_id: 't1',
      enabled_operations: ['run'],
      require_confirmation: true,
      alias: 'orders',
      config_override: { credential: { token: 'sk-1' } },
    });
    const shared = { ...form, tool: usableTool('t0'), alias: '' };
    expect(createPayload(shared)).toEqual({
      tool_id: 't0',
      enabled_operations: ['run'],
      require_confirmation: true,
    });
  });

  it('sends a new credential on edit only when replacing it', () => {
    const existing = binding('b1', { tool: { ...binding('b1').tool, ...PER_BINDING_BEARER } });
    const form = bindingFormOf(existing);
    expect(form.operations).toEqual(['run']);
    expect(bindingFormReady(form, true)).toBe(true);
    expect(updatePayload(form)).toEqual({
      enabled_operations: ['run'],
      require_confirmation: false,
    });
    const replaced = {
      ...form,
      replaceCredential: true,
      credential: { token: 'new', headers: {} },
    };
    expect(updatePayload(replaced)).toEqual({
      enabled_operations: ['run'],
      require_confirmation: false,
      config_override: { credential: { token: 'new' } },
    });
  });

  it('fills config instead of a credential on per-binding function tools', () => {
    const tool = {
      ...binding('b1').tool,
      type: 'function' as const,
      credential_mode: 'per_binding' as const,
    };
    expect(credentialShape(tool)).toBeNull();
    const existing = binding('b1', {
      tool,
      function_config: functionConfig({ config: { retries: 5 }, missing: ['base_url'] }),
    });
    const items = bindingConfigItems(existing);
    expect(items.map((item) => item.name)).toEqual(Object.keys(CONFIG_SCHEMA.properties));
    const form = bindingFormOf(existing);
    expect(form.config.values).toEqual({ base_url: '', retries: 5, verbose: false });
    expect(updatePayload(form, items)).toEqual({
      enabled_operations: ['run'],
      require_confirmation: false,
      config_override: { config: { retries: 5, verbose: false }, secrets: {} },
    });
    expect(bindingConfigItems(binding('b2'))).toEqual([]);
    expect(updatePayload(bindingFormOf(binding('b2')))).not.toHaveProperty('config_override');
  });

  it('binds a skill as a whole, with or without scripts', () => {
    const tool = usableTool('sk1', { type: 'skill', credential_mode: 'per_binding' });
    const form = { ...emptyBindingForm(), tool };
    expect(isSkill(tool)).toBe(true);
    expect(isSkill(usableTool('t0'))).toBe(false);
    expect(credentialShape(tool)).toBeNull();
    expect(bindingFormReady(form, false)).toBe(true);
    expect(createPayload(form)).toEqual({
      tool_id: 'sk1',
      enabled_operations: [],
      require_confirmation: false,
    });
    const existing = binding('b1', { tool: { ...binding('b1').tool, type: 'skill' } });
    expect(updatePayload(bindingFormOf(existing))).toEqual({ require_confirmation: false });
  });

  it('lists the scripts of a skill, falling back to the ones on the binding', () => {
    const bound = [bindingOperation('publish', { side_effect: true })];
    expect(scriptRows([toolOperation('check', { description: '检查' })], bound)).toEqual([
      { name: 'check', description: '检查', sideEffect: false },
    ]);
    expect(scriptRows([], bound)).toEqual([{ name: 'publish', description: '', sideEffect: true }]);
    expect(scriptRows([])).toEqual([]);
  });

  it('lists bindable operations plus enabled ones that are no longer bindable', () => {
    const rows = operationRows(
      [toolOperation('search', { title: '查询' }), toolOperation('refund', { side_effect: true })],
      [
        bindingOperation('search'),
        bindingOperation('legacy', {
          available: false,
          unavailable_code: 'TOOL_OPERATION_REMOVED',
        }),
      ],
    );
    expect(rows).toEqual([
      { operation: 'search', title: '查询', sideEffect: false, unavailable: null },
      { operation: 'refund', title: 'refund', sideEffect: true, unavailable: null },
      {
        operation: 'legacy',
        title: 'legacy',
        sideEffect: false,
        unavailable: 'TOOL_OPERATION_REMOVED',
      },
    ]);
  });

  it('summarises confirmation and maps unavailable codes', () => {
    const confirmed = bindingOperation('a', { requires_confirmation: true });
    expect(confirmLevel(binding('b1', { operations: [confirmed] }))).toBe('all');
    expect(confirmLevel(binding('b1', { operations: [confirmed, bindingOperation('b')] }))).toBe(
      'some',
    );
    expect(confirmLevel(binding('b1'))).toBe('none');
    expect(operationStatusKey('TOOL_OPERATION_PENDING_REVIEW')).toBe(
      'agentTools.operationStatus.TOOL_OPERATION_PENDING_REVIEW',
    );
    expect(operationStatusKey('PACKAGE_CONFIG_MISSING')).toBe(
      'agentTools.operationStatus.PACKAGE_CONFIG_MISSING',
    );
    expect(operationStatusKey('SOMETHING_NEW')).toBe('agentTools.operationStatus.unavailable');
    expect(modelCapabilityFor(['b1'])).toBe('tool_call');
    expect(modelCapabilityFor([])).toBeUndefined();
  });

  it('lists missing, empty and repeated selections as their own rows', () => {
    const loaded = [binding('b1'), binding('b2')];
    const rows = bindingRows(loaded, ['b2', 'gone', 'b2', ''], true);
    expect(rows.map((row) => [row.id, row.binding?.id ?? null, row.position])).toEqual([
      ['b1', 'b1', -1],
      ['b2', 'b2', 0],
      ['gone', null, 1],
      ['b2', 'b2', 2],
      ['', null, 3],
    ]);
    expect(bindingRows(loaded, ['gone'], false).map((row) => row.id)).toEqual(['b1', 'b2']);
  });
});

describe('credential form', () => {
  it('bounds match the API schemas', () => {
    expect(boundsOf('HttpCredentialUpdateIn', 'name').maxLength).toBe(CREDENTIAL_NAME_MAX_LENGTH);
    expect(boundsOf('HttpCredentialUpdateIn', 'allowed_origin').maxLength).toBe(ORIGIN_MAX_LENGTH);
    expect(boundsOf('HeaderCredentialCreateIn', 'header_name').maxLength).toBe(
      HEADER_NAME_MAX_LENGTH,
    );
  });

  it('accepts only scheme://host[:port] origins', () => {
    expect(originValid('https://api.example.com')).toBe(true);
    expect(originValid('http://10.0.0.1:8080/')).toBe(true);
    expect(originValid('https://api.example.com/v1')).toBe(false);
    expect(originValid('ftp://api.example.com')).toBe(false);
    expect(originValid('https://user@api.example.com')).toBe(false);
  });

  it('normalizes origins like the backend before comparing', () => {
    expect(normalizeOrigin(' HTTPS://API.Example.com/ ')).toBe('https://api.example.com:443');
    expect(normalizeOrigin('http://10.0.0.1')).toBe('http://10.0.0.1:80');
    expect(normalizeOrigin('https://api.example.com:8443')).toBe('https://api.example.com:8443');
    expect(normalizeOrigin('not an origin')).toBe('not an origin');
  });

  it('needs every field to create and only the secret to rotate', () => {
    const form = {
      ...emptyCredentialForm(),
      name: '订单',
      origin: 'https://a.com',
      kind: 'header',
    };
    const typed = form as ReturnType<typeof emptyCredentialForm>;
    expect(credentialFormFilled(typed, 'create', true)).toBe(false);
    typed.headerName = 'X-Api-Key';
    typed.secret = { ...typed.secret, value: 'v' };
    expect(credentialFormFilled(typed, 'create', true)).toBe(true);
    expect(credentialFormFilled({ ...typed, name: '' }, 'rotate', true)).toBe(true);
    const noSecret = { ...typed, headerName: '', secret: emptyCredentialForm().secret };
    expect(credentialFormFilled(noSecret, 'edit', false)).toBe(true);
    expect(credentialFormFilled(noSecret, 'edit', true)).toBe(false);
    expect(credentialErrors({ ...typed, origin: 'a.com' }, 'create').origin).toBe('格式不对');
  });

  it('builds payloads by kind and sends only changed fields on edit', () => {
    const form = {
      ...emptyCredentialForm(),
      name: ' 订单 ',
      kind: 'basic' as const,
      origin: 'https://a.com',
      secret: { token: '', username: 'u', password: 'p', value: '' },
    };
    expect(createCredentialPayload(form)).toEqual({
      name: '订单',
      allowed_origin: 'https://a.com',
      kind: 'basic',
      secret: { username: 'u', password: 'p' },
    });
    expect(rotateCredentialPayload(form)).toEqual({ secret: { username: 'u', password: 'p' } });
    const credential = {
      id: 'c1',
      name: '订单',
      kind: 'basic' as const,
      header_name: null,
      allowed_origin: 'https://a.com:443',
      hint: 'u:…',
      created_at: '',
      updated_at: '',
      etag: '"1"',
    };
    const same = { ...credentialFormOf(credential), origin: 'https://A.com/' };
    expect(originChanged(same, credential)).toBe(false);
    expect(editCredentialPayload({ ...same, name: '订单2' }, credential, false)).toEqual({
      name: '订单2',
    });
    const moved = { ...form, name: '订单', origin: 'https://b.com' };
    expect(originChanged(moved, credential)).toBe(true);
    expect(editCredentialPayload(moved, credential, true)).toEqual({
      allowed_origin: 'https://b.com',
      secret: { username: 'u', password: 'p' },
    });
  });
});
