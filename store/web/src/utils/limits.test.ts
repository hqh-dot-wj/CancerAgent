import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { describe, expect, it } from 'vitest';
import { isTotpCode } from '@/components/auth/totp';
import {
  COMMENT_MAX_LENGTH,
  EMAIL_MAX_LENGTH,
  EMAIL_PATTERN,
  NAME_MAX_LENGTH,
  NAMESPACE_MAX_LENGTH,
  PACKAGE_MAX_BYTES,
  PASSWORD_MAX_LENGTH,
  PASSWORD_MIN_LENGTH,
  PUBLISHER_NAME_PATTERN,
  REVOKE_NOTE_MAX_LENGTH,
  SEARCH_MAX_LENGTH,
} from './limits';

interface Schema {
  minLength?: number;
  maxLength?: number;
  pattern?: string;
  anyOf?: Schema[];
  properties?: Record<string, Schema>;
}

interface Contract {
  paths: Record<string, Record<string, { parameters?: { name: string; schema: Schema }[] }>>;
  components: { schemas: Record<string, Schema> };
}

const contract = JSON.parse(
  readFileSync(resolve('../../docs/api/store-openapi.json'), 'utf8'),
) as Contract;

/** 请求体里的字段；可以为空的取不为空的那一支 */
function field(schema: string, name: string): Schema {
  const found = contract.components.schemas[schema]?.properties?.[name];
  if (!found) {
    throw new Error(`契约里没有 ${schema}.${name}`);
  }
  return found.anyOf?.[0] ?? found;
}

function queryField(path: string, name: string): Schema {
  const parameters = contract.paths[path]?.get?.parameters ?? [];
  const found = parameters.find((item) => item.name === name);
  if (!found) {
    throw new Error(`契约里没有 ${path}?${name}=`);
  }
  return found.schema.anyOf?.[0] ?? found.schema;
}

describe('输入的上限和格式同契约一致', () => {
  it.each([
    ['InvitationAccept', 'password', PASSWORD_MAX_LENGTH],
    ['AccountLinkAccept', 'password', PASSWORD_MAX_LENGTH],
    ['LoginRequest', 'password', PASSWORD_MAX_LENGTH],
    ['TotpStartRequest', 'password', PASSWORD_MAX_LENGTH],
    ['LoginRequest', 'email', EMAIL_MAX_LENGTH],
    ['InvitationCreate', 'email', EMAIL_MAX_LENGTH],
    ['PublisherCreate', 'owner_email', EMAIL_MAX_LENGTH],
    ['InvitationAccept', 'display_name', NAME_MAX_LENGTH],
    ['PublisherCreate', 'display_name', NAME_MAX_LENGTH],
    ['PublisherCreate', 'name', NAME_MAX_LENGTH],
    ['NamespaceClaim', 'namespace', NAMESPACE_MAX_LENGTH],
    ['ApproveRequest', 'comment', COMMENT_MAX_LENGTH],
    ['RejectRequest', 'comment', COMMENT_MAX_LENGTH],
    ['RevokeRequest', 'note', REVOKE_NOTE_MAX_LENGTH],
  ])('%s.%s 最多 %i 个字', (schema, name, limit) => {
    expect(field(schema, name).maxLength).toBe(limit);
  });

  it('密码最短几位', () => {
    expect(field('InvitationAccept', 'password').minLength).toBe(PASSWORD_MIN_LENGTH);
    expect(field('AccountLinkAccept', 'password').minLength).toBe(PASSWORD_MIN_LENGTH);
  });

  it.each([
    ['/store/api/v1/packages', 'q', SEARCH_MAX_LENGTH],
    ['/store/api/v1/packages', 'publisher', NAME_MAX_LENGTH],
    ['/store/api/v1/publishers', 'q', SEARCH_MAX_LENGTH],
    ['/store/api/v1/admin/accounts', 'q', SEARCH_MAX_LENGTH],
  ])('筛选 %s?%s= 最多 %i 个字', (path, name, limit) => {
    expect(queryField(path, name).maxLength).toBe(limit);
  });

  it('邮箱、发布者标识、验证码的格式', () => {
    for (const [schema, name] of [
      ['LoginRequest', 'email'],
      ['InvitationCreate', 'email'],
      ['PublisherCreate', 'owner_email'],
    ] as const) {
      expect(field(schema, name).pattern).toBe(EMAIL_PATTERN.source);
    }
    expect(field('PublisherCreate', 'name').pattern).toBe(PUBLISHER_NAME_PATTERN.source);

    const code = new RegExp(field('LoginRequest', 'totp_code').pattern ?? '');
    for (const value of ['123456', '000000', '12345', '1234567', '12345a', '１２３４５６', '']) {
      expect(isTotpCode(value), value).toBe(code.test(value));
    }
  });

  it('包文件最大 8 MiB（docs/design/store-v1.md 3.5）', () => {
    expect(PACKAGE_MAX_BYTES).toBe(8 * 1024 * 1024);
  });
});
