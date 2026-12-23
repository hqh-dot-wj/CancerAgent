/** U+001F 以前的控制字符和 DEL：浏览器解析地址时会丢掉它们，可能拼出 // */
const MAX_CONTROL_CHAR = 0x1f;
const DELETE_CHAR = 0x7f;

function hasUnsafeChar(value: string): boolean {
  return [...value].some((char) => {
    const code = char.charCodeAt(0);
    return code <= MAX_CONTROL_CHAR || code === DELETE_CHAR || char === '\\';
  });
}

/** 登录后跳回的地址只接受站内的路径（单个 / 开头），其余一律用 fallback，防止开放重定向 */
export function safeRedirect(target: unknown, fallback = '/'): string {
  if (typeof target !== 'string' || !target.startsWith('/') || target.startsWith('//')) {
    return fallback;
  }
  return hasUnsafeChar(target) ? fallback : target;
}
