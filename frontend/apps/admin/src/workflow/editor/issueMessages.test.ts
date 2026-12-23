import { describe, expect, it } from 'vitest';
import { i18n } from '@/plugins/i18n';
import type { IssueCode } from '../dsl/types';

/**
 * 问题码文案的覆盖（admin-agent-v1.md 第 11.4 节「文案覆盖」）：生成的 IssueCode 每个都有 agentIssues.<CODE>。
 * 用 Record 列全：后端加了问题码、跑过 make gen-api 后这里编译不过，要来补文案。
 */
const ISSUE_CODES: Record<IssueCode, true> = {
  NODE_ID_DUPLICATE: true,
  EDGE_DUPLICATE: true,
  GRAPH_TOO_LARGE: true,
  START_MISSING: true,
  START_DUPLICATE: true,
  NODE_TYPE_UNAVAILABLE: true,
  FEATURE_UNAVAILABLE: true,
  KIND_NODE_MISMATCH: true,
  EDGE_DANGLING: true,
  HANDLE_UNKNOWN: true,
  NODE_UNREACHABLE: true,
  PATH_NOT_TERMINATED: true,
  CYCLE: true,
  CONTAINER_EDGE_CROSSING: true,
  CONTAINER_NODE_FORBIDDEN: true,
  OUTLET_UNCONNECTED: true,
  FIELD_REQUIRED: true,
  FIELD_INVALID: true,
  NAME_DUPLICATE: true,
  HANDLE_RESERVED: true,
  HARNESS_UNSUPPORTED: true,
  REF_NOT_FOUND: true,
  REF_NOT_UPSTREAM: true,
  REF_TYPE_MISMATCH: true,
  REF_UNTRUSTED: true,
  OP_TYPE_MISMATCH: true,
  MODEL_NOT_FOUND: true,
  MODEL_DISABLED: true,
  MODEL_CAPABILITY_MISSING: true,
  MODEL_NOT_USABLE: true,
  KB_NOT_FOUND: true,
  KB_NOT_USABLE: true,
  TOOL_BINDING_NOT_FOUND: true,
  TOOL_OPERATION_NOT_FOUND: true,
  TOOL_OPERATION_PENDING_REVIEW: true,
  TOOL_OPERATION_REMOVED: true,
  TOOL_DISABLED: true,
  TOOL_REVOKED: true,
  TOOL_NOT_USABLE: true,
  TOOL_ARGUMENT_MISSING: true,
  TOOL_OUTPUTS_CHANGED: true,
  TOOL_FUNCTIONS_TOO_MANY: true,
  FUNCTION_CONFIG_MISSING: true,
  PACKAGE_CONFIG_MISSING: true,
  SKILL_BINDING_INVALID: true,
  HTTP_TARGET_NOT_ALLOWED: true,
  CREDENTIAL_NOT_FOUND: true,
  CREDENTIAL_ORIGIN_MISMATCH: true,
  SECRET_IN_DSL: true,
  SUBFLOW_NOT_FOUND: true,
  SUBFLOW_NOT_PUBLISHED: true,
  SUBFLOW_NOT_USABLE: true,
  CALL_CYCLE: true,
  CALL_DEPTH_EXCEEDED: true,
  SUBFLOW_INPUT_MISSING: true,
  SUBFLOW_OUTPUTS_CHANGED: true,
  SUBFLOW_PAUSE_UNSUPPORTED: true,
  CONTAINER_PAUSE_UNSUPPORTED: true,
};

/** 取值要翻译的参数：后端 drafts.py 的 GRAPH_TOO_LARGE item、validation/structure.py 的 FEATURE_* */
const GRAPH_ITEMS = ['nodes', 'edges', 'conversation_variables', 'bytes'];
const FEATURES = [
  'error_retry',
  'error_default',
  'error_fail_branch',
  'tool_bindings',
  'container',
];

describe('agentIssues messages', () => {
  it.each(['zh-CN', 'en'])('cover every issue code in %s', (locale) => {
    const keys = [
      ...Object.keys(ISSUE_CODES).map((code) => `agentIssues.${code}`),
      ...GRAPH_ITEMS.map((item) => `agentIssues.graphItems.${item}`),
      ...FEATURES.map((feature) => `agentIssues.features.${feature}`),
      'agentIssues.detailed.REF_TYPE_MISMATCH',
      'agentIssues.detailed.TOOL_OPERATION_NOT_FOUND',
      'agentIssues.detailed.TOOL_OPERATION_PENDING_REVIEW',
      'agentIssues.detailed.TOOL_OPERATION_REMOVED',
    ];
    const missing = keys.filter((key) => !i18n.global.te(key, locale));
    expect(missing).toEqual([]);
  });
});
