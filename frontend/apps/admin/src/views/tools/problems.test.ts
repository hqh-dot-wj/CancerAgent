import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, describe, expect, it } from 'vitest';
import { unmountAll } from '@/testing';
import { messageTexts } from '../models/shared/fixtures';
import { toolProblem } from './fixtures';
import { showStaleProblem, toolProblemText } from './problems';

describe('toolProblemText', () => {
  it('appends the reason to connection and validation errors', () => {
    expect(toolProblemText(toolProblem('MCP_CONNECT_FAILED', 502, '连接超时'))).toBe(
      '连不上 MCP 服务：连接超时',
    );
    expect(toolProblemText(toolProblem('HEADER_NOT_ALLOWED', 400, 'Host'))).toBe(
      '请求头名不合规：Host',
    );
    expect(toolProblemText(toolProblem('MCP_CONNECT_FAILED', 502))).toBe('连不上 MCP 服务');
  });

  it('appends the reason to function analysis and secret errors', () => {
    expect(
      toolProblemText(toolProblem('FUNCTION_ANALYZE_FAILED', 400, 'SyntaxError：第 3 行')),
    ).toBe('代码分析失败：SyntaxError：第 3 行');
    expect(toolProblemText(toolProblem('SECRET_TOO_SHORT', 400, '至少 8 个字符：api_key'))).toBe(
      '密钥太短：至少 8 个字符：api_key',
    );
    expect(toolProblemText(toolProblem('EXECUTOR_UNAVAILABLE', 503, '连接被拒绝'))).toBe(
      '执行服务暂时不可用',
    );
  });

  it('says why a package cannot be installed or upgraded', () => {
    expect(toolProblemText(toolProblem('PACKAGE_INCOMPATIBLE', 409, '要求平台 >=2'))).toBe(
      '这个版本和当前平台不兼容：要求平台 >=2',
    );
    expect(toolProblemText(toolProblem('PERMISSIONS_CHANGED', 409, 'x'))).toBe(
      '权限有变化，请重新确认',
    );
    expect(toolProblemText(toolProblem('TOOL_OPERATIONS_REQUIRED', 400))).toBe('至少选一个操作');
    expect(toolProblemText(toolProblem('PACKAGE_TIMEOUT_EXCEEDED', 400, '最多 30 秒'))).toBe(
      '超时不能超过包规定的上限：最多 30 秒',
    );
  });

  it('says which binding needs its secrets entered again', () => {
    expect(
      toolProblemText(toolProblem('PACKAGE_SECRETS_UNREADABLE', 409, '绑定 text（智能体 a-1）')),
    ).toBe('密钥配置无法解密，请先重新填写：绑定 text（智能体 a-1）');
    expect(toolProblemText(toolProblem('PACKAGE_SECRETS_UNREADABLE', 409))).toBe(
      '密钥配置无法解密，请先重新填写',
    );
  });

  it('adds the request id to server errors', () => {
    const error = new ProblemDetailError({
      type: 'about:blank',
      title: 'Bad Gateway',
      status: 502,
      code: 'MCP_CONNECT_FAILED',
      detail: '证书无效',
      request_id: 'req-1',
    });
    expect(toolProblemText(error)).toBe('连不上 MCP 服务：证书无效（请求编号 req-1）');
  });

  it('uses the plain text for other codes', () => {
    expect(toolProblemText(toolProblem('TOOL_NAME_DUPLICATE', 409, '名称 x 已存在'))).toBe(
      '已有同名的工具',
    );
    expect(toolProblemText(toolProblem('ETAG_MISMATCH', 412))).toBe('内容已被他人修改，请刷新');
    expect(toolProblemText(toolProblem('TOOLHUB_UNINITIALIZED', 503))).toBe(
      '工具中心尚未完成初始化',
    );
  });
});

describe('showStaleProblem', () => {
  afterEach(unmountAll);

  it('tells once for each reload, whichever request fails first', () => {
    const [first, second] = [{}, {}];
    showStaleProblem(toolProblem('PACKAGE_ARCHIVE_UNAVAILABLE', 503), first);
    showStaleProblem(toolProblem('TOOL_DISABLED', 409), first);
    showStaleProblem(toolProblem('TOOL_DISABLED', 409), second);
    expect(messageTexts()).toEqual(['读不到已安装的包', '工具已停用']);
  });
});
