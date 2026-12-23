import type { components } from '@agent-platform/api-client';
import { problemExtensions } from '@agent-platform/api-client';
import { api, requestWithMeta } from './client';
import type { FunctionConfigIn } from './toolFunctions';
import { TOOLS_PATH } from './toolBindings';
import { toolPath, type ToolOut } from './tools';

type Schemas = components['schemas'];

/*
 * 从仓库装的包（docs/design/store-v1.md 7.7「安装」「工具」）：安装、升级、切换版本、配置、技能的内容。
 * 工具的通用接口（详情、设置、启停、删除、引用、授权）沿用 api/tools.ts。
 * - 看包和技能要 tool.read，配置要 tool.manage，安装、升级、切换要 tool.install；
 * - 安装、升级、切换都要带上确认过的权限摘要值（permissions_sha256）：和目录里的对不上是
 *   409 PERMISSIONS_CHANGED，重新取版本给人确认；
 * - 包不合规是 409 PACKAGE_INVALID，扩展成员 issues 列出问题，用 packageIssues(error) 取；
 *   配置不合规是 400 FUNCTION_CONFIG_INVALID，用 api/toolFunctions.ts 的 schemaIssues(error) 取。
 *   写接口都走 requestWithMeta 保留扩展成员。
 * 错误码的文案在 locales/tools 的 errors 下。
 */

/** ToolOut.package：装着的包和版本、有没有新版本、撤回、吊销、工具级的配置（per_binding 时为空） */
export type PackageToolOut = Schemas['PackageToolOut'];
export type PackageRevocationOut = Schemas['PackageRevocationOut'];
/** 包的详情：当前版本的权限、保留的版本、能升到的版本 */
export type ToolPackageOut = Schemas['ToolPackageOut'];
/** 保留的一个版本；changes 是换到它以后权限的变化，当前版本为空 */
export type PackageVersionItem = Schemas['PackageVersionItem'];
export type PackageVersionStatus = Schemas['PackageVersionStatus'];
export type PackageInstallIn = Schemas['PackageInstallIn'];
export type PackageVersionIn = Schemas['PackageVersionIn'];
export type PackageIssueOut = Schemas['PackageIssueOut'];
/** 技能的说明和文件目录；body 是 SKILL.md 正文，按纯文本显示 */
export type ToolSkillOut = Schemas['ToolSkillOut'];
export type SkillFileOut = Schemas['SkillFileOut'];
export type SkillFileContentOut = Schemas['SkillFileContentOut'];

function packagePath(toolId: string, suffix = ''): string {
  return toolPath(toolId, `/package${suffix}`);
}

function isIssue(value: unknown): value is PackageIssueOut {
  const item = value as Partial<PackageIssueOut> | null;
  return typeof item?.path === 'string' && typeof item.message === 'string';
}

/** PACKAGE_INVALID 带的 issues；不是这种错误时为空数组 */
export function packageIssues(error: unknown): PackageIssueOut[] {
  const { issues } = problemExtensions(error);
  return Array.isArray(issues) ? issues.filter(isIssue) : [];
}

/** 安装后是停用的，填好配置再启用；一个包只能装一次。重名 409 TOOL_NAME_DUPLICATE */
export async function installPackage(
  body: PackageInstallIn,
  idempotencyKey: string,
): Promise<ToolOut> {
  const { data } = await requestWithMeta<ToolOut>(`${TOOLS_PATH}/install`, {
    method: 'POST',
    body,
    idempotencyKey,
  });
  return data;
}

export function getToolPackage(toolId: string, signal?: AbortSignal): Promise<ToolPackageOut> {
  return api.request<ToolPackageOut>(packagePath(toolId), { signal });
}

/** 换成更高的版本：配置保留，所有绑定马上改用新版本 */
export async function upgradePackage(toolId: string, body: PackageVersionIn): Promise<ToolOut> {
  const { data } = await requestWithMeta<ToolOut>(packagePath(toolId, '/upgrade'), {
    method: 'POST',
    body,
  });
  return data;
}

/** 切换到保留着的版本；不看目录，仓库关了、过期了也能用。被吊销的 409 PACKAGE_VERSION_REVOKED */
export async function activatePackageVersion(
  toolId: string,
  body: PackageVersionIn,
): Promise<ToolOut> {
  const { data } = await requestWithMeta<ToolOut>(packagePath(toolId, '/activate'), {
    method: 'POST',
    body,
  });
  return data;
}

/** 工具级的配置和密钥，只给 shared 的工具；If-Match 是工具的 etag */
export async function updatePackageConfig(
  tool: Pick<ToolOut, 'id' | 'etag'>,
  body: FunctionConfigIn,
): Promise<ToolOut> {
  const { data } = await requestWithMeta<ToolOut>(packagePath(tool.id, '/config'), {
    method: 'PUT',
    body,
    ifMatch: tool.etag,
  });
  return data;
}

/** 当前版本的说明和文件目录 */
export function getToolSkill(toolId: string, signal?: AbortSignal): Promise<ToolSkillOut> {
  return api.request<ToolSkillOut>(toolPath(toolId, '/skill'), { signal });
}

/** 一个文件的内容；二进制文件没有 text，过长的截断（truncated） */
export function getSkillFile(
  toolId: string,
  path: string,
  signal?: AbortSignal,
): Promise<SkillFileContentOut> {
  return api.request<SkillFileContentOut>(toolPath(toolId, '/skill/file'), {
    query: { path },
    signal,
  });
}
