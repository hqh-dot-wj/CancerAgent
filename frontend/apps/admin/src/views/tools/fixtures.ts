/**
 * 工具中心各页测试共用的数据（只给 *.test.ts 用）。弹窗、确认框等 DOM 操作沿用
 * views/models/shared/fixtures.ts 的那一套。
 */
import { ProblemDetailError, ProblemExtensionsError } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import type {
  CatalogOperationOut,
  ConnectionTestOut,
  EgressRuleOut,
  OperationDefinitionOut,
  OperationDetailOut,
  OperationPreviewOut,
  ToolListItem,
  ToolOut,
  ToolReferenceOut,
} from '@/api/tools';

const HASH_LENGTH = 64;
const TIMEOUT_MS = 30000;
const CONCURRENCY = 10;
const RATE_LIMIT = 120;
const HTTPS_PORT = 443;
const BAD_REQUEST = 400;
const CONFLICT = 409;

export const SYNCED_AT = '2026-12-20T06:03:09Z';

/** 64 位十六进制的定义哈希：hash('a') → aaaa… */
export function hash(char: string): string {
  return char.repeat(HASH_LENGTH);
}

export function page<T>(items: T[]): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total: items.length, total_capped: false };
}

export function toolItem(id: string, extra: Partial<ToolListItem> = {}): ToolListItem {
  return {
    id,
    name: `工具 ${id}`,
    type: 'mcp',
    source: 'manual',
    update_available: false,
    status: 'enabled',
    server_origin: `https://${id}.example.com:443`,
    auth_kind: 'bearer',
    auth_header_names: [],
    credential_mode: 'shared',
    operation_count: 2,
    pending_review_count: 0,
    sync_status: 'ok',
    last_synced_at: SYNCED_AT,
    my_actions: ['view', 'use', 'grant'],
    ...extra,
  };
}

export function tool(id: string, extra: Partial<ToolOut> = {}): ToolOut {
  return {
    id,
    name: `工具 ${id}`,
    description: null,
    type: 'mcp',
    source: 'manual',
    status: 'enabled',
    server_origin: `https://${id}.example.com:443`,
    server_url_hint: `https://${id}.example.com/mcp`,
    auth: { kind: 'bearer', header_names: [], hint: 'Bearer sk-ab…xyz' },
    credential_mode: 'shared',
    protocol_version: '2026-07-28',
    server_info: { name: 'demo-server', title: null, version: '1.2.0' },
    timeout_ms: TIMEOUT_MS,
    max_concurrency: CONCURRENCY,
    rate_limit_per_minute: RATE_LIMIT,
    operation_count: 2,
    pending_review_count: 1,
    sync_status: 'ok',
    sync_warnings: [],
    last_synced_at: SYNCED_AT,
    next_sync_at: null,
    last_sync_error: null,
    last_call_error: null,
    last_call_error_at: null,
    created_by: 'u-me',
    created_at: SYNCED_AT,
    updated_at: SYNCED_AT,
    my_actions: ['view', 'use', 'grant'],
    etag: `W/"${id}-1"`,
    ...extra,
  };
}

const OBJECT_SCHEMA = { type: 'object', properties: { q: { type: 'string' } } };

export function preview(
  name: string,
  extra: Partial<OperationPreviewOut> = {},
): OperationPreviewOut {
  return {
    name,
    title: `标题 ${name}`,
    description: `描述 ${name}`,
    input_schema: OBJECT_SCHEMA,
    output_schema: null,
    annotations: null,
    definition_hash: hash('a'),
    side_effect: true,
    warnings: [],
    ...extra,
  };
}

export function connection(
  operations: OperationPreviewOut[],
  extra: Partial<ConnectionTestOut> = {},
): ConnectionTestOut {
  return {
    protocol_version: '2026-07-28',
    server_info: { name: 'demo-server', title: 'Demo', version: '1.2.0' },
    operations,
    warnings: [],
    ...extra,
  };
}

export function catalogOp(
  name: string,
  extra: Partial<CatalogOperationOut> = {},
): CatalogOperationOut {
  return {
    operation: name,
    title: `标题 ${name}`,
    description: `描述 ${name}`,
    input_schema: OBJECT_SCHEMA,
    output_schema: null,
    review_status: 'approved',
    enabled: true,
    side_effect: true,
    side_effect_source: 'annotation',
    timeout_ms: TIMEOUT_MS,
    warnings: [],
    ...extra,
  };
}

export function definition(extra: Partial<OperationDefinitionOut> = {}): OperationDefinitionOut {
  return {
    title: '查询订单',
    description: '按订单号查询',
    input_schema: OBJECT_SCHEMA,
    output_schema: null,
    annotations: null,
    ...extra,
  };
}

export function operationDetail(
  name: string,
  extra: Partial<OperationDetailOut> = {},
): OperationDetailOut {
  return {
    operation: name,
    review_status: 'approved',
    enabled: true,
    side_effect: true,
    side_effect_source: 'annotation',
    current_definition: definition(),
    current_hash: hash('b'),
    approved_definition: definition(),
    approved_hash: hash('b'),
    approved_at: SYNCED_AT,
    approved_by: 'u-me',
    first_seen_at: SYNCED_AT,
    last_seen_at: SYNCED_AT,
    warnings: [],
    ...extra,
  };
}

export function reference(
  agentId: string,
  extra: Partial<ToolReferenceOut> = {},
): ToolReferenceOut {
  return {
    agent_id: agentId,
    agent_name: `智能体 ${agentId}`,
    binding_id: `bind_${agentId}`,
    alias: 'crm',
    in_use: false,
    version: null,
    ...extra,
  };
}

export function rule(id: string, extra: Partial<EgressRuleOut> = {}): EgressRuleOut {
  return {
    id,
    scheme: 'https',
    host: `${id}.example.com`,
    port: HTTPS_PORT,
    path_prefix: '/',
    enabled: true,
    note: null,
    created_by: 'u-me',
    created_at: SYNCED_AT,
    updated_at: SYNCED_AT,
    etag: `W/"${id}-1"`,
    ...extra,
  };
}

/** 后端返回的 problem+json 错误，可以带 detail */
export function toolProblem(
  code: string,
  status = BAD_REQUEST,
  detail?: string,
): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: code, status, code, detail });
}

/** requestWithMeta 抛的 409 *_IN_USE：带扩展成员 references */
export function inUseProblem(code: string, references: unknown[]): ProblemExtensionsError {
  return new ProblemExtensionsError(
    { type: 'about:blank', title: code, status: CONFLICT, code },
    { references },
  );
}
