/**
 * 函数工具各页测试共用的数据（只给 *.test.ts 用）。工具的通用字段沿用 ../fixtures.ts 的 tool()。
 */
import { ProblemExtensionsError } from '@agent-platform/api-client';
import { EditorView } from '@codemirror/view';
import type {
  FunctionConfigOut,
  FunctionDraftOut,
  FunctionTestOut,
  FunctionVersionItem,
  FunctionVersionOut,
  SchemaIssueOut,
  StreamTextOut,
} from '@/api/toolFunctions';
import type { ToolOut } from '@/api/tools';
import { hash, SYNCED_AT, tool } from '../fixtures';
import { MEMORY_DEFAULT } from './functionForm';

const BAD_REQUEST = 400;
const ELAPSED_MS = 320;

export const SOURCE = [
  'def main(*, text: str, ctx) -> dict:',
  '    """把文本转成大写。"""',
  '    return {"result": text.upper()}',
  '',
].join('\n');

export const INPUT_SCHEMA = {
  type: 'object',
  properties: { text: { type: 'string', description: '要转换的文本' } },
  required: ['text'],
  additionalProperties: false,
};

/** 两项必填（地址、密钥），一项有默认值，一项开关 */
export const CONFIG_SCHEMA = {
  type: 'object',
  properties: {
    base_url: { type: 'string', title: '服务地址' },
    api_key: { type: 'string', title: '密钥', 'x-secret': true },
    retries: { type: 'integer', title: '重试次数', default: 2 },
    verbose: { type: 'boolean', title: '详细日志' },
  },
  required: ['base_url', 'api_key', 'retries'],
};

export function functionConfig(extra: Partial<FunctionConfigOut> = {}): FunctionConfigOut {
  return {
    config_schema: CONFIG_SCHEMA,
    config: { base_url: 'https://api.example.com' },
    secret_hints: {},
    missing: ['api_key'],
    ...extra,
  };
}

/** 发布过两版、当前是 v2、所有智能体共用配置的函数工具 */
export function functionTool(id: string, extra: Partial<ToolOut> = {}): ToolOut {
  return tool(id, {
    type: 'function',
    server_origin: null,
    server_url_hint: null,
    auth: { kind: 'none', header_names: [], hint: null },
    protocol_version: null,
    server_info: null,
    operation_count: 1,
    pending_review_count: 0,
    last_synced_at: null,
    function: {
      current_version_id: 'fnv_2',
      current_version_number: 2,
      operation: 'upper',
      config: functionConfig(),
    },
    ...extra,
  });
}

export function functionDraft(extra: Partial<FunctionDraftOut> = {}): FunctionDraftOut {
  return {
    tool_id: 'fn1',
    operation: 'upper',
    description: '把文本转成大写',
    source: SOURCE,
    input_schema: INPUT_SCHEMA,
    output_schema: null,
    config_schema: {},
    allowed_domains: [],
    memory_mb: MEMORY_DEFAULT,
    side_effect: true,
    operation_locked: false,
    current_version_id: null,
    current_version_number: null,
    updated_by: 'u-me',
    updated_at: SYNCED_AT,
    etag: 'W/"draft-1"',
    ...extra,
  };
}

export function versionItem(
  number: number,
  extra: Partial<FunctionVersionItem> = {},
): FunctionVersionItem {
  return {
    id: `fnv_${number}`,
    number,
    operation: 'upper',
    note: null,
    side_effect: true,
    memory_mb: MEMORY_DEFAULT,
    current: false,
    created_by: 'u-me',
    created_at: SYNCED_AT,
    ...extra,
  };
}

export function functionVersion(
  number: number,
  extra: Partial<FunctionVersionOut> = {},
): FunctionVersionOut {
  return {
    ...versionItem(number),
    description: '把文本转成大写',
    source: SOURCE,
    source_sha256: hash('c'),
    input_schema: INPUT_SCHEMA,
    output_schema: null,
    config_schema: {},
    allowed_domains: [],
    ...extra,
  };
}

export function stream(text: string, truncated = false): StreamTextOut {
  return { text, truncated, total_bytes: text.length };
}

export function testOut(extra: Partial<FunctionTestOut> = {}): FunctionTestOut {
  return {
    status: 'succeeded',
    output: { result: 'HI' },
    output_issues: [],
    error_code: null,
    error_message: null,
    traceback: null,
    stdout: stream(''),
    stderr: stream(''),
    elapsed_ms: ELAPSED_MS,
    ...extra,
  };
}

/** requestWithMeta 抛的 400：带扩展成员 issues */
export function issuesProblem(
  code: string,
  issues: SchemaIssueOut[],
  detail?: string,
): ProblemExtensionsError {
  return new ProblemExtensionsError(
    { type: 'about:blank', title: code, status: BAD_REQUEST, code, detail },
    { issues },
  );
}

/** scope 里第一个 CodeMirror 编辑器 */
export function editorIn(scope: ParentNode | null | undefined): EditorView | null {
  const dom = scope?.querySelector<HTMLElement>('.cm-editor');
  return dom ? EditorView.findFromDOM(dom) : null;
}

/** 整段换掉编辑器里的文字，当作人输入的 */
export function replaceText(view: EditorView | null, text: string): void {
  view?.dispatch({ changes: { from: 0, to: view.state.doc.length, insert: text } });
}

/** 编辑器里标出问题的地方：[标出的文字, 说明] */
export function markedTexts(scope: ParentNode | null | undefined): [string, string][] {
  return [...(scope?.querySelectorAll<HTMLElement>('.cm-issue') ?? [])].map((mark) => [
    mark.textContent ?? '',
    mark.title,
  ]);
}
