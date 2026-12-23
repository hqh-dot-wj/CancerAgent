import { apiPath, request } from './http';
import type {
  Changes,
  CursorPage,
  FileContent,
  FileDiff,
  FileEntry,
  PackageDetail,
  PackageListItem,
  PackageRef,
  PackageType,
  RevokeInput,
  RevokeResult,
  UploadResult,
  VersionBrief,
  VersionDetail,
  VersionRef,
  VersionStatus,
} from './types';

/** 包和版本（docs/design/store-v1.md 4.5、4.7、4.8） */

export interface PackageQuery {
  q?: string;
  /** 发布者的 name，仓库人员用 */
  publisher?: string;
  type?: PackageType;
  /** 最近一次上传的版本的状态 */
  status?: VersionStatus;
  cursor?: string;
}

function versionPath({ namespace, name, version }: VersionRef): string {
  return apiPath`/packages/${namespace}/${name}/versions/${version}`;
}

export function listPackages(query: PackageQuery): Promise<CursorPage<PackageListItem>> {
  return request('/packages', { query: { ...query } });
}

export function uploadPackage(file: File): Promise<UploadResult> {
  const body = new FormData();
  body.append('file', file);
  return request('/packages/uploads', { method: 'POST', body });
}

export function getPackage({ namespace, name }: PackageRef): Promise<PackageDetail> {
  return request(apiPath`/packages/${namespace}/${name}`);
}

export function getVersion(ref: VersionRef): Promise<VersionDetail> {
  return request(versionPath(ref));
}

export function listFiles(ref: VersionRef): Promise<FileEntry[]> {
  return request(`${versionPath(ref)}/files`);
}

/** 太大的文本文件默认只给开头一段（truncated 为真），full 时给全文 */
export function getFile(ref: VersionRef, path: string, full = false): Promise<FileContent> {
  const query = { path, full: full ? 'true' : undefined };
  return request(`${versionPath(ref)}/file`, { query });
}

/** 和上一个已发布版本比：权限的变化，增删改的文件 */
export function getChanges(ref: VersionRef): Promise<Changes> {
  return request(`${versionPath(ref)}/changes`);
}

export function getFileDiff(ref: VersionRef, path: string): Promise<FileDiff> {
  return request(`${versionPath(ref)}/diff`, { query: { path } });
}

export function withdrawVersion(ref: VersionRef): Promise<VersionBrief> {
  return request(`${versionPath(ref)}/withdraw`, { method: 'POST' });
}

export function restoreVersion(ref: VersionRef): Promise<VersionBrief> {
  return request(`${versionPath(ref)}/restore`, { method: 'POST' });
}

export function revokeVersion(ref: VersionRef, input: RevokeInput): Promise<RevokeResult> {
  return request(`${versionPath(ref)}/revoke`, { method: 'POST', body: input });
}

export function revokePackage(ref: PackageRef, input: RevokeInput): Promise<RevokeResult> {
  const { namespace, name } = ref;
  return request(apiPath`/packages/${namespace}/${name}/revoke`, { method: 'POST', body: input });
}
