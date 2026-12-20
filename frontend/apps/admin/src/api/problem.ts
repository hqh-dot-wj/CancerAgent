import { describeProblem, problemCode } from '@agent-platform/api-client';
import { ElMessage } from 'element-plus';
import { i18n } from '@/plugins/i18n';

/**
 * 把接口错误转成一句可展示的话，规则见 api-client 的 describeProblem：
 * 有 errors.<CODE> 文案时用它；否则用后端的 detail / title；5xx 附上请求编号便于排障；
 * fetch 本身失败（TypeError）显示网络错误；不是后端给的响应（没有 code）显示「请求失败」。
 */
export function problemMessage(error: unknown): string {
  return describeProblem(error, i18n.global);
}

/** 用消息提示展示接口错误（ConfirmAction 失败时的默认处理） */
export function showProblem(error: unknown): void {
  ElMessage.error(problemMessage(error));
}

/**
 * 表单提交失败时：错误码是 fieldCode（如重名）就返回说明，由调用方挂到那个字段下；
 * 其余错误用消息提示，返回空串（字段下不留旧的错误）。
 * @example nameError.value = fieldProblem(error, 'GROUP_NAME_TAKEN');
 */
export function fieldProblem(error: unknown, fieldCode: string): string {
  if (problemCode(error) === fieldCode) {
    return problemMessage(error);
  }
  showProblem(error);
  return '';
}
