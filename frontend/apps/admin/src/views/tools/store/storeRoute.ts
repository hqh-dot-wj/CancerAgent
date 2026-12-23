import type { RouteLocationRaw } from 'vue-router';
import type { ToolType } from '@/api/toolFunctions';
import { ROUTE_NAMES } from '@/router/routes';

/** 仓库里有这两种包，MCP 工具只在后台注册（docs/design/store-v1.md 3.1） */
export const PACKAGE_TYPES: readonly ToolType[] = ['function', 'skill'];

const HTTP_PROTOCOLS: ReadonlySet<string> = new Set(['https:', 'http:']);

/** 仓库里这个包的详情页；包 ID 是「命名空间/名字」 */
export function storePackageRoute(packageId: string): RouteLocationRaw {
  const [namespace = '', name = ''] = packageId.split('/');
  return { name: ROUTE_NAMES.toolStorePackage, params: { namespace, name } };
}

/** 清单、仓库给的网址只有 http、https 的才当链接用；别的返回空串 */
export function externalUrl(value: string | null | undefined): string {
  return value && URL.canParse(value) && HTTP_PROTOCOLS.has(new URL(value).protocol) ? value : '';
}
