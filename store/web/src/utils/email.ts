import { hasInvisible } from './invisible';
import { EMAIL_PATTERN } from './limits';

/** 邮箱哪里不对，返回文案的键，没问题的为空。粘贴来的可能带着零宽字符，看着没错，要单独说 */
export function emailIssue(email: string): string | undefined {
  if (hasInvisible(email)) {
    return 'common.invisibleChar';
  }
  return EMAIL_PATTERN.test(email) ? undefined : 'common.emailInvalid';
}
