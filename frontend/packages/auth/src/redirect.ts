/** 最大的 C0 控制字符（U+001F）与 DEL：URL 解析时会被丢弃或改写，可能拼出 // */
const MAX_C0_CONTROL = 0x1f;
const DELETE_CHAR = 0x7f;
const PROBE_ORIGIN = 'http://redirect.invalid';

function hasUnsafeChar(value: string): boolean {
  for (let index = 0; index < value.length; index += 1) {
    const code = value.charCodeAt(index);
    if (code <= MAX_C0_CONTROL || code === DELETE_CHAR || value[index] === '\\') {
      return true;
    }
  }
  return false;
}

/** 兜底：按浏览器的规则解析一遍，确认仍在同一来源 */
function isSameOrigin(value: string): boolean {
  try {
    return new URL(value, PROBE_ORIGIN).origin === PROBE_ORIGIN;
  } catch {
    return false;
  }
}

/**
 * 登录后跳回的地址只接受站内相对路径（以单个 / 开头），其余一律回到 fallback：
 * 拒绝 //host、/\host、协议（https:、javascript:）、反斜杠和控制字符，防止开放重定向。
 */
export function safeRedirect(target: unknown, fallback: string): string {
  if (typeof target !== 'string' || !target.startsWith('/') || target.startsWith('//')) {
    return fallback;
  }
  if (hasUnsafeChar(target) || !isSameOrigin(target)) {
    return fallback;
  }
  return target;
}
