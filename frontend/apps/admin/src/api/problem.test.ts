import { type ProblemDetail, ProblemDetailError } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { i18n, setI18nLocale } from '@/plugins/i18n';
import { fieldProblem, problemMessage } from './problem';

function error(problem: Partial<ProblemDetail>): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: '', status: 400, ...problem });
}

describe('problemMessage', () => {
  afterEach(() => {
    setI18nLocale('zh-CN');
  });

  it.each([
    ['INVALID_CREDENTIALS', '账号或密码错误'],
    ['ACCOUNT_DISABLED', '账号已停用'],
    ['ACCOUNT_LOCKED', '账号已锁定'],
    ['TOO_MANY_ATTEMPTS', '尝试次数过多'],
    ['INVALID_CURRENT_PASSWORD', '当前密码错误'],
  ])('maps %s to its message', (code, text) => {
    expect(problemMessage(error({ code, title: '后端标题' }))).toBe(text);
  });

  it('falls back to the backend detail, then the title', () => {
    expect(
      problemMessage(
        error({
          code: 'PASSWORD_POLICY_VIOLATION',
          title: '密码不符合要求',
          detail: '不能等于用户名',
        }),
      ),
    ).toBe('不能等于用户名');
    // PERMISSION_DENIED 故意不配前端文案：后端按场景给不同标题（如「不能修改这条授权」）
    expect(problemMessage(error({ code: 'PERMISSION_DENIED', title: '不能修改这条授权' }))).toBe(
      '不能修改这条授权',
    );
    expect(problemMessage(error({}))).toBe('请求失败');
  });

  it('adds the request id to server errors', () => {
    expect(
      problemMessage(
        error({ status: 500, code: 'INTERNAL_SERVER_ERROR', title: 'x', request_id: 'req-9' }),
      ),
    ).toBe('服务器出错（请求编号 req-9）');
    expect(
      problemMessage(error({ status: 409, code: 'CONFLICT', title: '冲突', request_id: 'req-9' })),
    ).toBe('冲突');
  });

  it('does not show the title of responses that did not come from the backend', () => {
    // 网关、代理返回的 HTML 或 JSON 不带 code，标题可能是英文的 Bad Gateway
    expect(problemMessage(error({ status: 502, title: 'Bad Gateway' }))).toBe('请求失败');
    expect(problemMessage(error({ status: 502, title: 'Bad Gateway', request_id: 'r1' }))).toBe(
      '请求失败（请求编号 r1）',
    );
    setI18nLocale('en');
    expect(problemMessage(error({ status: 404, title: '找不到' }))).toBe('Request failed');
  });

  it('reports network failures and unknown errors', () => {
    expect(problemMessage(new TypeError('Failed to fetch'))).toBe('网络连接失败');
    expect(problemMessage('weird')).toBe('请求失败');
  });

  it('follows the current locale', () => {
    setI18nLocale('en');
    expect(i18n.global.locale.value).toBe('en');
    expect(problemMessage(error({ code: 'INVALID_CREDENTIALS' }))).toBe(
      'Incorrect username or password',
    );
  });
});

describe('fieldProblem', () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('returns the message of the field error and shows the others as a toast', () => {
    const toast = vi.spyOn(ElMessage, 'error').mockImplementation(() => ({ close: vi.fn() }));
    const taken = error({ status: 409, code: 'GROUP_NAME_TAKEN', title: 'taken' });
    expect(fieldProblem(taken, 'GROUP_NAME_TAKEN')).toBe('同一上级下已有同名部门');
    expect(toast).not.toHaveBeenCalled();

    const denied = error({ status: 403, code: 'PERMISSION_DENIED', title: '没有权限' });
    expect(fieldProblem(denied, 'GROUP_NAME_TAKEN')).toBe('');
    expect(toast).toHaveBeenCalledExactlyOnceWith('没有权限');
  });
});
