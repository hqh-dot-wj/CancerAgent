import type { components, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api, apiConfig } from './client';
import { toCursorPage } from './page';

type Schemas = components['schemas'];

/*
 * 仓库目录（docs/design/store-v1.md 7.7「仓库」）：同步状态、包、版本、README、图标。
 * 数据来自平台按签名核对过的目录，不是直接转发仓库的接口。
 * - 看目录要 tool.read，立即同步要 tool.install；安装在 api/packages.ts；
 * - 没有启用仓库时全部是 404 STORE_NOT_ENABLED，菜单、按钮按它隐藏（stores/toolStore.ts）；
 * - 包 ID 是「命名空间/名字」，两段都在路径里。
 * 错误码的文案在 locales/tools 的 errors 下。
 */

/** syncing 为真时有一次同步正在跑；health 是上一次的结果 */
export type StoreStatusOut = Schemas['StoreStatusOut'];
export type StoreSyncHealth = Schemas['StoreSyncHealth'];
export type StoreSyncError = Schemas['StoreSyncError'];
/** 最近吊销的一条：影响到的工具、版本；current 是吊销时正用着这个版本 */
export type StoreRevocationOut = Schemas['StoreRevocationOut'];
export type RevokeReason = Schemas['RevokeReason'];
export type RiskLevel = Schemas['RiskLevel'];
/** 列表的一项；最新版本、风险等级、图标都取最新的正式版 */
export type StorePackageItem = Schemas['StorePackageItem'];
/** 详情：多了全部版本，版本号高的在前 */
export type StorePackageOut = Schemas['StorePackageOut'];
export type StoreVersionItem = Schemas['StoreVersionItem'];
export type StoreVersionStatus = Schemas['StoreVersionStatus'];
/** 一个版本：权限摘要、装不了的原因（blocks）、和当前安装相比的变化（changes） */
export type StoreVersionOut = Schemas['StoreVersionOut'];
export type InstallBlockOut = Schemas['InstallBlockOut'];
export type PermissionSummaryOut = Schemas['PermissionSummaryOut'];
export type PermissionDiffOut = Schemas['PermissionDiffOut'];
export type PermissionChangeOut = Schemas['PermissionChangeOut'];
export type StoreReadmeOut = Schemas['StoreReadmeOut'];

export type StorePackageQuery = NonNullable<
  operations['list_store_packages_endpoint_api_admin_v1_store_packages_get']['parameters']['query']
>;

const STORE_PATH = '/admin/v1/store';

function packagePath(packageId: string): string {
  const segments = packageId.split('/').map((segment) => encodeURIComponent(segment));
  return `${STORE_PATH}/packages/${segments.join('/')}`;
}

function versionPath(packageId: string, version: string, suffix = ''): string {
  return `${packagePath(packageId)}/versions/${encodeURIComponent(version)}${suffix}`;
}

export function getStoreStatus(signal?: AbortSignal): Promise<StoreStatusOut> {
  return api.request<StoreStatusOut>(`${STORE_PATH}/status`, { signal });
}

/** 立即同步：投递一次后台任务就返回，进度看返回的和之后再取的 syncing；已有一次在跑时不再投递 */
export function requestStoreSync(): Promise<StoreStatusOut> {
  return api.request<StoreStatusOut>(`${STORE_PATH}/sync`, { method: 'POST' });
}

/** q 按显示名、包 ID 查；最近更新的在前 */
export async function listStorePackages(
  query: StorePackageQuery = {},
  signal?: AbortSignal,
): Promise<CursorPage<StorePackageItem>> {
  const page = await api.request<Schemas['CursorPage_StorePackageItem_']>(
    `${STORE_PATH}/packages`,
    { query, signal },
  );
  return toCursorPage(page);
}

export function getStorePackage(packageId: string, signal?: AbortSignal): Promise<StorePackageOut> {
  return api.request<StorePackageOut>(packagePath(packageId), { signal });
}

export function getStoreVersion(
  packageId: string,
  version: string,
  signal?: AbortSignal,
): Promise<StoreVersionOut> {
  return api.request<StoreVersionOut>(versionPath(packageId, version), { signal });
}

/** 没有 README 的版本是 404 PACKAGE_FILE_NOT_FOUND，先看 StoreVersionOut.has_readme */
export function getStoreReadme(
  packageId: string,
  version: string,
  signal?: AbortSignal,
): Promise<StoreReadmeOut> {
  return api.request<StoreReadmeOut>(versionPath(packageId, version, '/readme'), { signal });
}

/** 给 <img> 用的地址：登录态在 Cookie 里，浏览器自己带上，图标又能照响应头缓存 */
export function storeIconUrl(packageId: string, version: string): string {
  return `${apiConfig.baseUrl}${versionPath(packageId, version, '/icon')}`;
}
