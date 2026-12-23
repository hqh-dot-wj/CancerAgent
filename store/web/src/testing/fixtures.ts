/** 测试和截图用的假数据，只含明显的假值；测试里按需覆盖字段 */
import type {
  Account,
  CheckReport,
  CursorPage,
  Me,
  Namespace,
  PackageDetail,
  PackageListItem,
  Publisher,
  ReviewQueueItem,
  VersionBrief,
  VersionDetail,
} from '@/api/types';

const PACKAGE_SIZE = 48_210;
const TIMEOUT_SECONDS = 120;
const MEMORY_MB = 512;
const SHA256 = '3b1f0c6e8d2a4f5b9c7e1d3a5f7b9c1e3d5f7a9b1c3e5d7f9a1b3c5d7e9f1a3b';

export const PUBLISHER_REF = { name: 'example-team', display_name: '示例团队' };
export const PACKAGE_ID = 'com.example/douyin-publisher';
export const PACKAGE_REF = {
  id: PACKAGE_ID,
  type: 'skill',
  display_name: '抖音作品发布',
  publisher: PUBLISHER_REF,
} as const;

export const OWNER: Me = {
  id: 'acc_owner',
  email: 'owner@example.test',
  display_name: '林一',
  kind: 'publisher',
  staff_role: null,
  totp_enabled: false,
  publisher: { ...PUBLISHER_REF, status: 'active', role: 'owner' },
};

export const MEMBER: Me = {
  ...OWNER,
  id: 'acc_member',
  email: 'member@example.test',
  display_name: '周二',
  publisher: { ...PUBLISHER_REF, status: 'active', role: 'member' },
};

export const DISABLED_OWNER: Me = {
  ...OWNER,
  publisher: { ...PUBLISHER_REF, status: 'disabled', role: 'owner' },
};

export const REVIEWER: Me = {
  id: 'acc_reviewer',
  email: 'reviewer@store.test',
  display_name: '吴三',
  kind: 'staff',
  staff_role: 'reviewer',
  totp_enabled: true,
  publisher: null,
};

export const ADMIN: Me = {
  ...REVIEWER,
  id: 'acc_admin',
  email: 'admin@store.test',
  display_name: '郑四',
  staff_role: 'admin',
};

export function pageOf<T>(items: T[], total = items.length): CursorPage<T> {
  return { items, next_cursor: null, has_more: false, total };
}

export function makeBrief(overrides: Partial<VersionBrief> = {}): VersionBrief {
  return {
    id: 'ver_0002',
    version: '1.2.0',
    status: 'in_review',
    pending_status: null,
    risk: 'L2',
    size: PACKAGE_SIZE,
    sha256: SHA256,
    uploaded_by: { id: OWNER.id, display_name: OWNER.display_name },
    created_at: '2026-12-22T06:30:00Z',
    published_at: null,
    ...overrides,
  };
}

const MANIFEST = {
  schemaVersion: 1,
  id: PACKAGE_ID,
  version: '1.2.0',
  type: 'skill',
  displayName: '抖音作品发布',
  summary: '通过抖音开放平台接口发布视频作品',
  license: 'Apache-2.0',
  homepage: 'https://example.test/douyin-publisher',
  platform: '>=1.0,<2',
  runtime: { base: 'python-3.13', requires: ['httpx>=0.27'] },
};

const PERMISSIONS = {
  type: 'skill',
  risk: 'L2',
  network: ['open.example.test'],
  subprocess: false,
  limits: { timeoutSeconds: TIMEOUT_SECONDS, memoryMb: MEMORY_MB },
  actions: [
    { name: 'check_video', sideEffect: false },
    { name: 'publish', sideEffect: true },
  ],
  secrets: ['client_secret'],
  runtime: ['httpx>=0.27'],
};

export function makeVersion(overrides: Partial<VersionDetail> = {}): VersionDetail {
  return {
    ...makeBrief(),
    package: PACKAGE_REF,
    manifest: MANIFEST,
    permissions: PERMISSIONS,
    permissions_sha256: SHA256,
    review_reasons: ['policy'],
    checks: [],
    reviews: [],
    claim: null,
    withdrawn_at: null,
    revocation: null,
    ...overrides,
  };
}

export function makeCheck(overrides: Partial<CheckReport> = {}): CheckReport {
  return {
    checker: 'structure',
    checker_version: '1',
    result: 'passed',
    findings: [],
    started_at: '2026-12-22T06:30:05Z',
    finished_at: '2026-12-22T06:30:06Z',
    ...overrides,
  };
}

export function makePackage(overrides: Partial<PackageDetail> = {}): PackageDetail {
  return {
    ...PACKAGE_REF,
    summary: MANIFEST.summary,
    created_at: '2026-11-02T02:00:00Z',
    versions: [makeBrief()],
    ...overrides,
  };
}

export function makeListItem(overrides: Partial<PackageListItem> = {}): PackageListItem {
  return {
    ...PACKAGE_REF,
    summary: MANIFEST.summary,
    latest: makeBrief(),
    updated_at: '2026-12-22T06:30:00Z',
    ...overrides,
  };
}

export function makeQueueItem(overrides: Partial<ReviewQueueItem> = {}): ReviewQueueItem {
  return {
    version_id: 'ver_0002',
    version: '1.2.0',
    package: PACKAGE_REF,
    risk: 'L2',
    reasons: ['policy'],
    uploaded_at: '2026-12-22T06:30:00Z',
    claim: null,
    ...overrides,
  };
}

export function makeNamespace(overrides: Partial<Namespace> = {}): Namespace {
  return {
    name: 'com.example',
    status: 'pending',
    record_name: '_agentpkg-challenge.example.com',
    record_value: 'agentpkg-verification=test-token-value-01',
    verifying: false,
    claimed_at: '2026-12-20T02:00:00Z',
    expires_at: '2099-12-27T02:00:00Z',
    verified_at: null,
    last_checked_at: null,
    last_error: null,
    ...overrides,
  };
}

export function makePublisher(overrides: Partial<Publisher> = {}): Publisher {
  return {
    ...PUBLISHER_REF,
    status: 'active',
    member_count: 2,
    package_count: 1,
    namespaces: ['com.example'],
    is_new: false,
    created_at: '2026-10-08T02:00:00Z',
    ...overrides,
  };
}

export function makeAccount(overrides: Partial<Account> = {}): Account {
  return { ...OWNER, status: 'active', created_at: '2026-10-08T02:00:00Z', ...overrides };
}
