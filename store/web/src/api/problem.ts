import { ElMessage } from 'element-plus';
import { i18n } from '@/plugins/i18n';
import { StoreApiError } from './http';

const HTTP_NOT_FOUND = 404;
const HTTP_SERVER_ERROR = 500;
/** 框架自己抛的错误：HTTP_404 是没有这个接口，HTTP_405 是方法不对 */
const FRAMEWORK_CODE_PREFIX = 'HTTP_';

/** 接口错误的错误码，如 VERSION_EXISTS；不是接口错误时为 undefined */
export function problemCode(error: unknown): string | undefined {
  return error instanceof StoreApiError ? error.code : undefined;
}

/** 后端说这个东西不存在。没有错误码的（网关给的）和接口路径本身不存在的（HTTP_404）不算 */
export function isNotFound(error: unknown): boolean {
  return (
    error instanceof StoreApiError &&
    error.status === HTTP_NOT_FOUND &&
    error.code !== undefined &&
    !error.code.startsWith(FRAMEWORK_CODE_PREFIX)
  );
}

function textOf(error: StoreApiError): string {
  const { t, te } = i18n.global;
  if (!error.code) {
    // 没有错误码的不是后端给的（如网关的 502 页面），标题只是状态文字，不拿来显示
    return t('errors.unknown');
  }
  const key = `errors.${error.code}`;
  return te(key) ? t(key) : error.title || error.detail || t('errors.unknown');
}

/**
 * 把错误转成一句能显示的话：有 errors.<错误码> 的文案就用它，没有就用后端给的标题；
 * 5xx 附上请求编号，便于排障；请求根本没发出去（TypeError）说是网络错误。
 */
export function problemMessage(error: unknown): string {
  const { t } = i18n.global;
  if (!(error instanceof StoreApiError)) {
    return t(error instanceof TypeError ? 'errors.network' : 'errors.unknown');
  }
  const message = textOf(error);
  return error.status >= HTTP_SERVER_ERROR && error.requestId
    ? t('errors.withRequestId', { message, id: error.requestId })
    : message;
}

export function showProblem(error: unknown): void {
  ElMessage.error(problemMessage(error));
}
