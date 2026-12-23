/**
 * 工具绑定、HTTP 凭据相关测试共用的样例和挂载（只给 *.test.ts 用）。
 * 测试里要 vi.mock('@/api/toolBindings')：createAgentTools 建的列表在第一次用到时会调 listToolBindings、
 * listHttpCredentials。
 */
import { ProblemDetailError } from '@agent-platform/api-client';
import { vi } from 'vitest';
import { type Component, defineComponent, h, markRaw, provide } from 'vue';
import type {
  BindingOperationOut,
  HttpCredentialOut,
  ToolBindingOut,
  ToolOperationOut,
  ToolUsableItem,
} from '@/api/toolBindings';
import { AGENT_TOOLS_KEY, type AgentTools, createAgentTools } from './useAgentTools';

export const AGENT_ID = 'agt_1';
const STAMP = '2026-12-01T08:00:00Z';
const OPERATION_TIMEOUT_MS = 30000;
const CONFLICT = 409;

export function bindingOperation(
  operation: string,
  extra: Partial<BindingOperationOut> = {},
): BindingOperationOut {
  return {
    operation,
    function_name: `fn__${operation}`,
    title: operation,
    input_schema: { type: 'object', properties: {} },
    output_schema: null,
    side_effect: false,
    requires_confirmation: false,
    available: true,
    unavailable_code: null,
    timeout_ms: OPERATION_TIMEOUT_MS,
    ...extra,
  };
}

export function binding(id: string, extra: Partial<ToolBindingOut> = {}): ToolBindingOut {
  return {
    id,
    alias: id,
    tool: {
      id: `tool_${id}`,
      name: `工具${id}`,
      type: 'mcp',
      status: 'enabled',
      credential_mode: 'shared',
      auth_kind: 'none',
      auth_header_names: [],
    },
    operations: [bindingOperation('run')],
    require_confirmation: false,
    credential: { configured: false, hint: null },
    rate_limit_per_minute: null,
    created_at: STAMP,
    updated_at: STAMP,
    etag: `"${id}-1"`,
    ...extra,
  };
}

export function usableTool(id: string, extra: Partial<ToolUsableItem> = {}): ToolUsableItem {
  return {
    id,
    name: `工具${id}`,
    type: 'mcp',
    status: 'enabled',
    credential_mode: 'shared',
    auth_kind: 'none',
    auth_header_names: [],
    operation_count: 1,
    my_actions: ['use'],
    ...extra,
  } as ToolUsableItem;
}

export function toolOperation(
  operation: string,
  extra: Partial<ToolOperationOut> = {},
): ToolOperationOut {
  return {
    operation,
    title: operation,
    description: '',
    input_schema: { type: 'object', properties: {} },
    output_schema: null,
    side_effect: false,
    timeout_ms: OPERATION_TIMEOUT_MS,
    ...extra,
  };
}

export function httpCredential(
  id: string,
  extra: Partial<HttpCredentialOut> = {},
): HttpCredentialOut {
  return {
    id,
    name: `凭据${id}`,
    kind: 'bearer',
    header_name: null,
    allowed_origin: 'https://api.example.com:443',
    hint: 'Bearer sk-ab…yz',
    created_at: STAMP,
    updated_at: STAMP,
    etag: `"${id}-1"`,
    ...extra,
  };
}

/** 页面提供的那一份；canEdit 默认有 */
export function agentTools(canEdit = true): AgentTools {
  return createAgentTools(AGENT_ID, { canView: true, canEdit });
}

/** 包一层：给下面的组件提供 tools（可以再交给 mountNode） */
export function withTools(component: Component, tools: AgentTools): Component {
  return markRaw(
    defineComponent({
      name: 'AgentToolsHost',
      inheritAttrs: false,
      setup(_, { attrs }) {
        provide(AGENT_TOOLS_KEY, tools);
        return () => h(component, attrs);
      },
    }),
  );
}

export function problem(code: string, status = CONFLICT, detail = ''): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: code, status, code, detail });
}

/** 最后打开的弹窗 */
export function lastDialog(): HTMLElement {
  return [...document.querySelectorAll<HTMLElement>('.el-dialog')].at(-1) as HTMLElement;
}

/** 等确认框出现，点确认；返回框里的说明 */
export async function acceptConfirm(): Promise<string> {
  const box = await vi.waitFor(() => {
    const found = document.querySelector<HTMLElement>('.el-message-box');
    if (!found) {
      throw new Error('确认框还没出现');
    }
    return found;
  });
  const text = box.querySelector('.el-message-box__message')?.textContent?.trim() ?? '';
  [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
  return text;
}

export function messageTexts(): string[] {
  return [...document.querySelectorAll('.el-message__content')].map(
    (item) => item.textContent?.trim() ?? '',
  );
}

/** 按 name 找输入框 */
export function inputNamed(name: string, scope: ParentNode = document.body): HTMLInputElement {
  return scope.querySelector<HTMLInputElement>(`[name="${name}"]`) as HTMLInputElement;
}

/** 按文字找弹窗里的按钮 */
export function buttonIn(scope: ParentNode, text: string): HTMLButtonElement | undefined {
  return [...scope.querySelectorAll<HTMLButtonElement>('button')].find(
    (button) => button.textContent?.trim() === text,
  );
}
