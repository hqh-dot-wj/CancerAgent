import { ProblemDetailError, problemCode } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { problemMessage } from '@/api/problem';
import { i18n } from '@/plugins/i18n';

/**
 * 工具中心的接口错误怎么显示。有文案的错误码默认只显示文案（describeProblem 的规则），
 * 下面这些的 detail 是要紧的原因（脱敏后的连接失败原因、哪个请求头、哪条规则不合规、
 * 函数代码导入时的「异常类型：消息」、哪几项密钥太短），接在文案后面。
 */
const DETAIL_CODES: ReadonlySet<string> = new Set([
  'MCP_CONNECT_FAILED',
  'TOOL_URL_NOT_ALLOWED',
  'HEADER_NOT_ALLOWED',
  'EGRESS_RULE_INVALID',
  'CREDENTIAL_MODE_MISMATCH',
  'CREDENTIAL_KIND_MISMATCH',
  'FUNCTION_ANALYZE_FAILED',
  'SECRET_TOO_SHORT',
]);
const HTTP_SERVER_ERROR = 500;

function detailOf(error: unknown): string | undefined {
  return error instanceof ProblemDetailError ? error.problem.detail : undefined;
}

/** 接口错误的一句话：带原因的错误码接上 detail，5xx 再附请求编号 */
export function toolProblemText(error: unknown): string {
  const code = problemCode(error);
  const detail = detailOf(error);
  const key = `errors.${code}`;
  if (!code || !detail || !DETAIL_CODES.has(code) || !i18n.global.te(key)) {
    return problemMessage(error);
  }
  const message = i18n.global.t('tools.problemWithDetail', { message: i18n.global.t(key), detail });
  const { status, request_id: requestId } = (error as ProblemDetailError).problem;
  return status >= HTTP_SERVER_ERROR && requestId
    ? i18n.global.t('errors.withRequestId', { message, id: requestId })
    : message;
}

export function showToolProblem(error: unknown): void {
  ElMessage.error(toolProblemText(error));
}
