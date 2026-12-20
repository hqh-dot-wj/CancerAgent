import type { PasswordPolicy } from './types';

/** 与后端默认值一致（app/core/config.py 的 password_min_length、app/iam/passwords.py） */
const DEFAULT_MIN_LENGTH = 15;
const DEFAULT_MAX_LENGTH = 128;

/** /me 还没带回策略时的兜底 */
export const DEFAULT_PASSWORD_POLICY: Readonly<PasswordPolicy> = Object.freeze({
  min_length: DEFAULT_MIN_LENGTH,
  max_length: DEFAULT_MAX_LENGTH,
});

/** 按字符计数，与后端一致（emoji、中文都算一个） */
export function passwordLength(value: string): number {
  return [...value].length;
}

export type NewPasswordIssue = 'tooShort' | 'unchanged';

/**
 * 改密时新密码的前端检查（其余规则如弱密码表、不能等于用户名由后端给出原因）。
 * 空值不报错，交给「必填」处理。
 */
export function newPasswordIssue(
  next: string,
  current: string,
  policy: PasswordPolicy,
): NewPasswordIssue | null {
  if (next === '') {
    return null;
  }
  if (passwordLength(next) < policy.min_length) {
    return 'tooShort';
  }
  return next === current ? 'unchanged' : null;
}

/** 确认密码与新密码不一致；空值不报错 */
export function confirmMismatch(next: string, confirm: string): boolean {
  return confirm !== '' && confirm !== next;
}
