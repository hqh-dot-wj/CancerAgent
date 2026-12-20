import { nameIssue, type NameIssue, type NameRuleOptions } from '@agent-platform/shared';
import { i18n } from '@/plugins/i18n';

const ISSUE_KEYS: Readonly<Record<NameIssue, string>> = {
  invisible: 'iam.names.invisible',
  slash: 'iam.names.slash',
};

/**
 * 姓名、部门名、角色名与描述的前端检查（规则见 @agent-platform/shared 的 nameIssue）：
 * 有问题时返回挂到字段下的说明，没问题时为空串。
 * @example nameError.value = nameIssueText(form.name, { path: true });
 */
export function nameIssueText(value: string, options?: NameRuleOptions): string {
  const issue = nameIssue(value, options);
  return issue ? i18n.global.t(ISSUE_KEYS[issue]) : '';
}
