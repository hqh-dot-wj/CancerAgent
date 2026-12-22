import { parseTemplate } from '../../dsl/template';

/**
 * HTTP 请求节点的地址模板（agent-v1.md 第 3.3 节，toolhub-v1.md 8.5 节）：协议、主机和端口要写死，
 * 第一个占位符只能出现在路径或查询串里。后端的完整规则在 app/agent/validation/http.py（url_fixed），
 * 这里只就地查占位符的位置，其余的（协议、端口、空白……）交给发布校验。
 * 纯函数，不依赖 Vue。
 */

/** 同后端 HttpTargetCheckIn.url 的上限 */
export const HTTP_TARGET_URL_MAX_LENGTH = 2048;

/** scheme://authority，同后端 _URL_HEAD */
const URL_HEAD = /^([A-Za-z][A-Za-z0-9+.-]*):\/\/([^/?#\s]*)/;
const AUTHORITY_ENDS = ['/', '?'] as const;
const USERINFO = '@';

/** 地址模板在第一个占位符之前写死的部分，没有占位符时是整个地址（同后端 static_prefix） */
export function staticPrefix(url: string): string {
  const first = parseTemplate(url).find((segment) => segment.kind === 'ref');
  return first ? url.slice(0, first.from) : url;
}

/** 有占位符，而它前面没有完整的 scheme://主机[:端口] 加 / 或 ?：占位符落在了协议、主机或端口里 */
export function placeholderInAuthority(url: string): boolean {
  const prefix = staticPrefix(url);
  if (prefix.length === url.length) {
    return false;
  }
  const head = URL_HEAD.exec(prefix);
  if (!head || !head[2]) {
    return true;
  }
  const rest = prefix.slice(head[0].length);
  return !AUTHORITY_ENDS.some((end) => rest.startsWith(end));
}

/** 卡片上显示的主机（含端口）；写死的部分里没有时为空串 */
export function urlHost(url: string): string {
  const authority = URL_HEAD.exec(staticPrefix(url))?.[2] ?? '';
  return authority.slice(authority.lastIndexOf(USERINFO) + 1);
}

/**
 * 目标检查发的地址：模板原样，只去掉首尾空白；写死的部分由后端截，没有占位符时它才知道路径是完整的
 * （toolhub-v1.md 8.5）。为空、太长或占位符位置不对时不查（返回 null）
 */
export function checkTarget(url: string): string | null {
  const target = url.trim();
  if (!target || target.length > HTTP_TARGET_URL_MAX_LENGTH || placeholderInAuthority(target)) {
    return null;
  }
  return target;
}
