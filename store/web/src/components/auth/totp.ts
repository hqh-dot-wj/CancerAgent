const TOTP_CODE = /^\d{6}$/;
const TOTP_LENGTH = 6;
const NOT_DIGIT = /\D/g;

/** 六位数字齐了才能提交 */
export function isTotpCode(value: string): boolean {
  return TOTP_CODE.test(value);
}

/** 输入、粘贴的内容整理成验证码。先去掉不是数字的再截短：验证器里复制出来的是「123 456」，先截会少一位 */
export function toTotpCode(text: string): string {
  return text.replace(NOT_DIGIT, '').slice(0, TOTP_LENGTH);
}
