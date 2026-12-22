import { getCurrentScope, onScopeDispose, shallowRef } from 'vue';
import { checkHttpTarget } from '@/api/toolBindings';
import type { AgentTools } from '@/views/agents/bindings/useAgentTools';
import { checkTarget } from './url';

/**
 * HTTP 请求节点的即时目标检查（admin-agent-v1.md 第 4.4 节，toolhub-v1.md 8.5 节）：地址失焦、换凭据时
 * 调 POST /agents/{id}/http-targets/check，发的是地址模板原样（url.ts 的 checkTarget）。
 * - 同一个地址和凭据只查一次；地址或凭据变了，旧结果不再显示；
 * - 查询失败（网络、接口还没好）不提示：发布校验还会再查一遍；
 * - 没有页面提供的工具上下文、没有 edit 时不查（接口要 edit）。
 * 结果按后端的口径分两处：凭据不存在、凭据的源对不上标在「认证」，其余标在地址。
 */

const CREDENTIAL_CODES: ReadonlySet<string> = new Set([
  'CREDENTIAL_NOT_FOUND',
  'CREDENTIAL_ORIGIN_MISMATCH',
]);
const NOT_ALLOWED = 'HTTP_TARGET_NOT_ALLOWED';

interface CheckResult {
  key: string;
  /** 不放行的原因；放行时为 null */
  code: string | null;
}

export interface TargetCheck {
  /** 地址失焦、换凭据时调 */
  run(url: string, credentialId: string): Promise<void>;
  /** 地址上要显示的问题码（这次的地址、凭据查过、不放行、原因不在凭据上） */
  urlCode(url: string, credentialId: string): string | null;
  /** 「认证」上要显示的问题码 */
  credentialCode(url: string, credentialId: string): string | null;
}

function keyOf(target: string, credentialId: string): string {
  return `${credentialId}\n${target}`;
}

/** 不放行的原因；放行时为 null */
async function codeOf(
  agentId: string,
  target: string,
  credentialId: string,
  signal: AbortSignal,
): Promise<string | null> {
  const body = { url: target, credential_id: credentialId || null };
  const checked = await checkHttpTarget(agentId, body, signal);
  return checked.allowed ? null : (checked.code ?? NOT_ALLOWED);
}

export function useTargetCheck(tools: AgentTools | null): TargetCheck {
  const result = shallowRef<CheckResult | null>(null);
  let controller: AbortController | null = null;

  if (getCurrentScope()) {
    onScopeDispose(() => controller?.abort());
  }

  /** 中止上一次，换一个新的 */
  function restart(): AbortController {
    controller?.abort();
    controller = new AbortController();
    return controller;
  }

  async function run(url: string, credentialId: string): Promise<void> {
    const target = checkTarget(url);
    if (!tools?.canEdit.value || target === null) {
      return;
    }
    const key = keyOf(target, credentialId);
    if (result.value?.key === key) {
      return;
    }
    const current = restart();
    try {
      const code = await codeOf(tools.agentId, target, credentialId, current.signal);
      if (controller === current) {
        result.value = { key, code };
      }
    } catch {
      // 查不了就不提示，发布校验会再查
    }
  }

  function codeFor(url: string, credentialId: string): string | null {
    const target = checkTarget(url);
    const current = result.value;
    return target !== null && current?.key === keyOf(target, credentialId) ? current.code : null;
  }

  return {
    run,
    urlCode: (url, credentialId) => {
      const code = codeFor(url, credentialId);
      return code !== null && !(credentialId && CREDENTIAL_CODES.has(code)) ? code : null;
    },
    credentialCode: (url, credentialId) => {
      const code = codeFor(url, credentialId);
      return code !== null && credentialId && CREDENTIAL_CODES.has(code) ? code : null;
    },
  };
}
