import { ProblemDetailError } from '@agent-platform/api-client';
import { describe, expect, it } from 'vitest';
import { toolProblem } from './fixtures';
import { toolProblemText } from './problems';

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
