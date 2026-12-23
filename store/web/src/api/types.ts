import type { components } from './generated/schema';

/** 接口的请求和响应类型，都来自 docs/api/store-openapi.json（pnpm gen:api） */
type Schemas = components['schemas'];

export type Me = Schemas['MeOut'];
export type MyPublisher = Schemas['MyPublisherOut'];
export type AccountKind = Schemas['AccountKind'];
export type ActiveStatus = Schemas['ActiveStatus'];
export type MemberRole = Schemas['MemberRole'];
export type Account = Schemas['AccountOut'];
export type LoginInput = Schemas['LoginRequest'];
export type TotpSecret = Schemas['TotpSecretOut'];
export type AccountLink = Schemas['AccountLinkOut'];
export type InvitationInfo = Schemas['InvitationInfoOut'];

export type Publisher = Schemas['PublisherOut'];
export type PublisherCreate = Schemas['PublisherCreate'];
export type PublisherCreated = Schemas['PublisherCreatedOut'];
export type Members = Schemas['MembersOut'];
export type Member = Schemas['MemberOut'];
export type Invitation = Schemas['InvitationOut'];
export type InvitationCreated = Schemas['InvitationCreatedOut'];
export type Namespace = Schemas['NamespaceOut'];

export type PackageType = Schemas['PackageType'];
export type PackageListItem = Schemas['PackageListItem'];
export type PackageDetail = Schemas['PackageDetail'];
export type VersionStatus = Schemas['VersionStatus'];
export type VersionBrief = Schemas['VersionBrief'];
export type VersionDetail = Schemas['VersionDetail'];
export type RiskLevel = Schemas['RiskLevel'];
export type UploadResult = Schemas['UploadOut'];
export type CheckReport = Schemas['CheckReportOut'];
export type CheckResult = Schemas['CheckResult'];
export type Finding = Schemas['Finding'];
export type FindingLevel = Schemas['FindingLevel'];
export type Review = Schemas['ReviewOut'];
export type Revocation = Schemas['RevocationOut'];
export type FileEntry = Schemas['FileOut'];
export type FileContent = Schemas['FileContentOut'];
export type Changes = Schemas['ChangesOut'];
export type PermissionChange = Schemas['PermissionChangeOut'];
export type FileChange = Schemas['FileChangeOut'];
export type FileDiff = Schemas['FileDiffOut'];
export type DiffLine = Schemas['DiffLine'];

export type ReviewQueueItem = Schemas['ReviewQueueItem'];
export type ReviewReason = Schemas['ReviewReason'];
export type ChecklistItem = Schemas['ChecklistItem'];
export type RevokeInput = Schemas['RevokeRequest'];
export type RevokeReason = Schemas['RevokeReason'];
export type RevokeResult = Schemas['RevokeOut'];

export type SigningStatus = Schemas['SigningStatusOut'];
export type SigningRole = Schemas['SigningRoleOut'];

/** 列表接口的游标分页 */
export interface CursorPage<T> {
  items: T[];
  next_cursor?: string | null;
  has_more: boolean;
  total: number;
}

/** 一个版本在接口路径上的三段：包 ID 里的斜杠把它分成命名空间和名称 */
export interface VersionRef {
  namespace: string;
  name: string;
  version: string;
}

export type PackageRef = Omit<VersionRef, 'version'>;
