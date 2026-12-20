import { describeProblem } from '@agent-platform/api-client';
import { i18n } from '@/plugins/i18n';

/**
 * 把接口错误转成一句可展示的话：有 errors.<CODE> 文案时用它，否则用后端的 detail / title；
 * 5xx 附上请求编号，fetch 本身失败显示网络错误。
 */
export function problemMessage(error: unknown): string {
  const { t, te } = i18n.global;
  return describeProblem(error, { t: (key, named) => t(key, named), te: (key) => te(key) });
}
