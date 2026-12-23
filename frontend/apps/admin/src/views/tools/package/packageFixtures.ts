/**
 * 仓库、安装对话框、已安装的包和技能各页测试共用的数据与操作（只给 *.test.ts 用）。
 * 工具的通用字段沿用 ../fixtures.ts，配置沿用 ../function/functionFixtures.ts。
 */
import { ProblemExtensionsError } from '@agent-platform/api-client';
import { expect } from 'vitest';
import type {
  PackageIssueOut,
  PackageToolOut,
  PackageVersionItem,
  ToolPackageOut,
  ToolSkillOut,
} from '@/api/packages';
import type {
  PermissionChangeOut,
  PermissionDiffOut,
  PermissionSummaryOut,
  StorePackageItem,
  StorePackageOut,
  StoreStatusOut,
  StoreVersionItem,
  StoreVersionOut,
} from '@/api/store';
import type { ToolOut } from '@/api/tools';
import { findByText, flush } from '@/testing';
import { dialog } from '../../models/shared/fixtures';
import { hash, SYNCED_AT, tool } from '../fixtures';
import { functionConfig } from '../function/functionFixtures';

const TIMEOUT_SECONDS = 60;
const MEMORY_MB = 256;
const PACKAGE_SIZE = 20480;
const SCRIPT_SIZE = 2048;
const IMAGE_SIZE = 4096;
const CONFLICT = 409;

export const PACKAGE_ID = 'com.example/orders';
export const SKILL_ID = 'com.example/publish';
export const EXPIRES_AT = '2026-12-27T06:03:09Z';

export function permissions(extra: Partial<PermissionSummaryOut> = {}): PermissionSummaryOut {
  return {
    network: ['api.example.test'],
    subprocess: false,
    limits: { timeout_seconds: TIMEOUT_SECONDS, memory_mb: MEMORY_MB },
    actions: [
      { name: 'query', side_effect: false },
      { name: 'refund', side_effect: true },
    ],
    secrets: ['api_key'],
    runtime: ['httpx'],
    ...extra,
  };
}

export function storeVersionItem(
  version: string,
  extra: Partial<StoreVersionItem> = {},
): StoreVersionItem {
  return {
    version,
    status: 'published',
    prerelease: version.includes('-'),
    risk: 'L1',
    published_at: SYNCED_AT,
    ...extra,
  };
}

export function storeVersion(
  version: string,
  extra: Partial<StoreVersionOut> = {},
): StoreVersionOut {
  return {
    ...storeVersionItem(version),
    package_id: PACKAGE_ID,
    type: 'function',
    platform: '>=1.0',
    size: PACKAGE_SIZE,
    sha256: hash('d'),
    permissions: permissions(),
    permissions_sha256: hash('e'),
    has_readme: true,
    has_icon: false,
    blocks: [],
    changes: null,
    ...extra,
  };
}

export function storeItem(id: string, extra: Partial<StorePackageItem> = {}): StorePackageItem {
  return {
    id,
    type: 'function',
    display_name: '订单工具',
    summary: '查询订单、退款',
    publisher: { name: 'example', display_name: '示例公司' },
    latest_version: '1.1.0',
    risk: 'L1',
    updated_at: SYNCED_AT,
    has_icon: false,
    installed: null,
    update_available: false,
    ...extra,
  };
}

export function storePackage(extra: Partial<StorePackageOut> = {}): StorePackageOut {
  return {
    ...storeItem(PACKAGE_ID),
    versions: [storeVersionItem('1.1.0'), storeVersionItem('1.0.0')],
    web_url: 'https://store.example.test/packages/com.example/orders',
    ...extra,
  };
}

export function storeStatus(extra: Partial<StoreStatusOut> = {}): StoreStatusOut {
  return {
    health: 'ok',
    syncing: false,
    last_attempt_at: SYNCED_AT,
    last_success_at: SYNCED_AT,
    expires_at: EXPIRES_AT,
    last_error_code: null,
    last_error_message: null,
    recent_revocations: [],
    web_url: 'https://store.example.test',
    ...extra,
  };
}

export function permissionChange(
  kind: PermissionChangeOut['kind'],
  extra: Partial<PermissionChangeOut> = {},
): PermissionChangeOut {
  return {
    kind,
    change: 'changed',
    name: null,
    before: null,
    after: null,
    expanded: false,
    ...extra,
  };
}

export function permissionDiff(
  changes: PermissionChangeOut[],
  baseVersion = '1.0.0',
): PermissionDiffOut {
  return {
    base_version: baseVersion,
    expanded: changes.some((item) => item.expanded),
    changes,
  };
}

/** 多了一个能访问的域名（扩大）、少了一个依赖 */
export const EXPANDED_DIFF = permissionDiff([
  permissionChange('runtime', { change: 'removed', name: 'httpx' }),
  permissionChange('network', { change: 'added', name: 'files.example.test', expanded: true }),
]);

/** ToolOut.package：装着 1.0.0，没有新版本，所有智能体共用配置 */
export function packageSummary(extra: Partial<PackageToolOut> = {}): PackageToolOut {
  return {
    package_id: PACKAGE_ID,
    version: '1.0.0',
    risk: 'L1',
    latest_version: null,
    withdrawn: false,
    revocation: null,
    config: functionConfig(),
    ...extra,
  };
}

export function packageTool(
  id: string,
  extra: Partial<ToolOut> = {},
  summary: Partial<PackageToolOut> = {},
): ToolOut {
  return tool(id, {
    name: '订单工具',
    type: 'function',
    source: 'store',
    server_origin: null,
    server_url_hint: null,
    auth: { kind: 'none', header_names: [], hint: null },
    protocol_version: null,
    server_info: null,
    pending_review_count: 0,
    last_synced_at: null,
    package: packageSummary(summary),
    ...extra,
  });
}

export function skillTool(id: string, extra: Partial<ToolOut> = {}): ToolOut {
  return packageTool(id, { name: '作品发布', type: 'skill', ...extra }, { package_id: SKILL_ID });
}

/** 保留着的一个版本；默认是当前版本 1.0.0 */
export function installedVersion(
  version: string,
  extra: Partial<PackageVersionItem> = {},
): PackageVersionItem {
  return {
    version,
    status: 'retained',
    risk: 'L1',
    permissions_sha256: hash('f'),
    changes: permissionDiff([]),
    revocation: null,
    installed_by: 'u-a',
    installed_at: SYNCED_AT,
    ...extra,
  };
}

export function toolPackage(extra: Partial<ToolPackageOut> = {}): ToolPackageOut {
  return {
    package_id: PACKAGE_ID,
    type: 'function',
    display_name: '订单工具',
    summary: '查询订单、退款',
    license: 'Apache-2.0',
    homepage: 'https://example.test/orders',
    publisher: { name: 'example', display_name: '示例公司' },
    version: '1.0.0',
    risk: 'L1',
    permissions: permissions(),
    permissions_sha256: hash('e'),
    versions: [installedVersion('1.0.0', { status: 'current', changes: null })],
    upgrades: [],
    web_url: null,
    ...extra,
  };
}

export function skillContent(extra: Partial<ToolSkillOut> = {}): ToolSkillOut {
  return {
    name: 'publish',
    description: '发布作品前检查素材',
    body: '# 发布\n\n先检查 <video> 再发布。',
    license: 'MIT',
    compatibility: null,
    metadata: { owner: '内容组' },
    allowed_tools: null,
    files: [
      { path: 'SKILL.md', size: SCRIPT_SIZE, is_text: true },
      { path: 'scripts/publish.py', size: SCRIPT_SIZE, is_text: true },
      { path: 'assets/cover.png', size: IMAGE_SIZE, is_text: false },
    ],
    ...extra,
  };
}

/** requestWithMeta 抛的 409：PACKAGE_INVALID 带扩展成员 issues */
export function packageProblem(
  code: string,
  issues: PackageIssueOut[] = [],
  detail?: string,
): ProblemExtensionsError {
  return new ProblemExtensionsError(
    { type: 'about:blank', title: code, status: CONFLICT, code, detail },
    issues.length > 0 ? { issues } : {},
  );
}

export function dialogButton(text: string): HTMLButtonElement {
  return findByText(text, 'button', dialog()) as HTMLButtonElement;
}

/**
 * 点对话框里的 action 提交，还没有结果时：「取消」点不了，没有右上角的 ×，按 Esc 也不关。
 * v-model 要等离场动画放完才变，所以看有没有开始关。
 */
export async function expectLocked(action: string): Promise<void> {
  dialogButton(action).click();
  await flush();
  expect(dialogButton(action).classList).toContain('is-loading');
  expect(dialogButton('取消').disabled).toBe(true);
  expect(dialog().querySelector('.el-dialog__headerbtn')).toBeNull();
  document.dispatchEvent(new KeyboardEvent('keydown', { code: 'Escape', key: 'Escape' }));
  await flush();
  expect(dialog().closest('.is-closing')).toBeNull();
}
