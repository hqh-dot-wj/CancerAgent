import type { ModelCapability } from '@/api/modelHub';
import type {
  BindingOperationOut,
  ToolBindingCreateIn,
  ToolBindingOut,
  ToolBindingUpdateIn,
  ToolOperationOut,
  ToolUsableItem,
} from '@/api/toolBindings';
import {
  type ConfigDraft,
  configDraftOf,
  type ConfigItem,
  configItems,
  configPayload,
} from '@/views/tools/function/configForm';

/**
 * 「添加工具」「编辑工具」弹窗的规则（admin-agent-v1.md 第 4.4 节「工具绑定」，toolhub-v1.md 第 7、9.2 节）：
 * - 启用的操作 1–50 项；有副作用的一律要确认，「需要确认」开关只管没有副作用的；
 * - 别名可选（不填时后端按工具名生成），保存后不能改；
 * - 工具设成每个绑定自带凭据（per_binding）时必须带凭据：bearer 填令牌，headers 按工具的请求头名逐个填；
 *   共用凭据（shared）的不能带；
 * - per_binding 的函数工具、技能（executor-v1.md 10.4）不带凭据，改在绑定上填配置和密钥：按 function_config
 *   里的 config_schema，非密钥的整份替换，密钥只改新填了的。可用的工具列表里没有 config_schema，
 *   所以新建时填不了，建好后再填；
 * - 技能（store-v1.md 12.2）整体绑定，不逐个选脚本：没有脚本的也能绑，新建时启用的操作传空数组，
 *   修改时不传。
 * 纯函数，不依赖 Vue。
 */

export type BindingTool = Pick<
  ToolUsableItem,
  'id' | 'name' | 'type' | 'status' | 'credential_mode' | 'auth_kind' | 'auth_header_names'
>;
export type UnavailableCode = NonNullable<BindingOperationOut['unavailable_code']>;

/** 同后端 ALIAS_MAX_LENGTH、ALIAS_PATTERN */
export const BINDING_ALIAS_MAX_LENGTH = 16;
const ALIAS_PATTERN = /^[a-z](?:[a-z0-9_]{0,14}[a-z0-9])?$/;
/** 同后端 BINDING_OPERATIONS_MAX */
export const ENABLED_OPERATIONS_MAX = 50;
/** 智能体节点最多勾几个绑定，同 AgentConfig.tool_binding_ids 的 maxItems */
export const TOOL_BINDING_IDS_MAX = 10;
/** 同后端 SECRET_VALUE_MAX_LENGTH */
export const SECRET_MAX_LENGTH = 4096;
/** 工具搜索词的长度上限，同 GET /tools 的 q */
export const TOOL_SEARCH_MAX_LENGTH = 128;

/** 别名的输入掩码：转小写，只留字母、数字、下划线，开头的数字和下划线丢掉 */
export function maskAlias(raw: string): string {
  return raw
    .toLowerCase()
    .replace(/[^a-z0-9_]/g, '')
    .replace(/^[^a-z]+/, '')
    .slice(0, BINDING_ALIAS_MAX_LENGTH);
}

/** 不填，或符合后端的别名格式（掩码之后只剩结尾是下划线这一种不合规） */
export function aliasValid(alias: string): boolean {
  return alias === '' || ALIAS_PATTERN.test(alias);
}

/** 从仓库装的技能 */
export function isSkill(tool: Pick<BindingTool, 'type'> | null | undefined): boolean {
  return tool?.type === 'skill';
}

/** 绑定要带的凭据：令牌、按名字填的请求头；不用带时为 null */
export type CredentialShape =
  { readonly kind: 'token' } | { readonly kind: 'headers'; readonly names: readonly string[] };

export function credentialShape(tool: BindingTool | null | undefined): CredentialShape | null {
  if (tool?.credential_mode !== 'per_binding' || tool.type !== 'mcp') {
    return null;
  }
  if (tool.auth_kind === 'bearer') {
    return { kind: 'token' };
  }
  return tool.auth_kind === 'headers' ? { kind: 'headers', names: tool.auth_header_names } : null;
}

export interface CredentialDraft {
  token: string;
  headers: Record<string, string>;
}

export function emptyCredential(): CredentialDraft {
  return { token: '', headers: {} };
}

export function credentialFilled(shape: CredentialShape | null, draft: CredentialDraft): boolean {
  if (shape === null) {
    return true;
  }
  if (shape.kind === 'token') {
    return draft.token !== '';
  }
  return shape.names.every((name) => (draft.headers[name] ?? '') !== '');
}

type CredentialIn = NonNullable<NonNullable<ToolBindingCreateIn['config_override']>['credential']>;

function credentialOf(shape: CredentialShape, draft: CredentialDraft): CredentialIn {
  if (shape.kind === 'token') {
    return { token: draft.token };
  }
  return {
    headers: Object.fromEntries(shape.names.map((name) => [name, draft.headers[name] ?? ''])),
  };
}

export interface BindingForm {
  tool: BindingTool | null;
  operations: string[];
  alias: string;
  requireConfirmation: boolean;
  credential: CredentialDraft;
  /** 编辑时：要更换凭据 */
  replaceCredential: boolean;
  /** per_binding 的函数工具、技能：绑定上的配置和这次新填的密钥 */
  config: ConfigDraft;
}

export function emptyBindingForm(): BindingForm {
  return {
    tool: null,
    operations: [],
    alias: '',
    requireConfirmation: false,
    credential: emptyCredential(),
    replaceCredential: false,
    config: configDraftOf([]),
  };
}

/** 绑定上要填的配置项：只有 per_binding 的函数工具、技能有 */
export function bindingConfigItems(binding: ToolBindingOut | null | undefined): ConfigItem[] {
  return configItems(binding?.function_config?.config_schema);
}

/** 编辑：从绑定取出现有的设置，凭据、密钥不回填（只写不读） */
export function bindingFormOf(binding: ToolBindingOut): BindingForm {
  return {
    ...emptyBindingForm(),
    tool: binding.tool,
    operations: binding.operations.map((item) => item.operation),
    alias: binding.alias,
    requireConfirmation: binding.require_confirmation,
    config: configDraftOf(bindingConfigItems(binding), binding.function_config?.config),
  };
}

function operationsReady(form: BindingForm): boolean {
  const count = form.operations.length;
  return isSkill(form.tool) || (count > 0 && count <= ENABLED_OPERATIONS_MAX);
}

/** 能提交：选了工具、启用了操作、该带的凭据填齐了（编辑时只在更换凭据时要填）；别名在提交时再查 */
export function bindingFormReady(form: BindingForm, editing: boolean): boolean {
  const shape = credentialShape(form.tool);
  const credentialOk =
    editing && !form.replaceCredential ? true : credentialFilled(shape, form.credential);
  return form.tool !== null && operationsReady(form) && credentialOk;
}

export function createPayload(form: BindingForm): ToolBindingCreateIn {
  const shape = credentialShape(form.tool);
  return {
    tool_id: form.tool?.id ?? '',
    enabled_operations: isSkill(form.tool) ? [] : [...form.operations],
    require_confirmation: form.requireConfirmation,
    ...(form.alias ? { alias: form.alias } : {}),
    ...(shape ? { config_override: { credential: credentialOf(shape, form.credential) } } : {}),
  };
}

/** items 是绑定上的配置项（bindingConfigItems），有时带上 config、secrets */
export function updatePayload(
  form: BindingForm,
  items: readonly ConfigItem[] = [],
): ToolBindingUpdateIn {
  const shape = credentialShape(form.tool);
  const credential =
    shape && form.replaceCredential ? { credential: credentialOf(shape, form.credential) } : null;
  const config = items.length > 0 ? configPayload(items, form.config) : null;
  return {
    ...(isSkill(form.tool) ? {} : { enabled_operations: [...form.operations] }),
    require_confirmation: form.requireConfirmation,
    ...(credential ? { config_override: credential } : {}),
    ...(config ? { config_override: config } : {}),
  };
}

/** 弹窗里的一行操作 */
export interface OperationRow {
  readonly operation: string;
  readonly title: string;
  readonly sideEffect: boolean;
  /** 不可用的原因：只有编辑时、绑定里已启用的操作上会有 */
  readonly unavailable: UnavailableCode | null;
}

/** 工具现在可以绑的操作，加上绑定里已启用、却不在其中的（待复核、已移除……），好让人取消勾选 */
export function operationRows(
  bindable: readonly ToolOperationOut[],
  enabled: readonly BindingOperationOut[] = [],
): OperationRow[] {
  const states = new Map(enabled.map((item) => [item.operation, item]));
  const rows: OperationRow[] = bindable.map((item) => ({
    operation: item.operation,
    title: item.title.trim() || item.operation,
    sideEffect: item.side_effect,
    unavailable: unavailableOf(states.get(item.operation)),
  }));
  const listed = new Set(bindable.map((item) => item.operation));
  for (const item of enabled.filter((current) => !listed.has(current.operation))) {
    rows.push({
      operation: item.operation,
      title: item.title.trim() || item.operation,
      sideEffect: item.side_effect,
      unavailable: unavailableOf(item),
    });
  }
  return rows;
}

function unavailableOf(item: BindingOperationOut | undefined): UnavailableCode | null {
  return item && !item.available ? (item.unavailable_code ?? 'TOOL_DISABLED') : null;
}

/** 技能绑定里只读列出的一个脚本 */
export interface ScriptRow {
  readonly name: string;
  readonly description: string;
  readonly sideEffect: boolean;
}

/** 技能的脚本：取可绑的操作（带说明）；工具停用、吊销后那个接口是空的，改用绑定上的，没有说明 */
export function scriptRows(
  bindable: readonly ToolOperationOut[],
  bound: readonly BindingOperationOut[] = [],
): ScriptRow[] {
  if (bindable.length > 0) {
    return bindable.map((item) => ({
      name: item.operation,
      description: item.description,
      sideEffect: item.side_effect,
    }));
  }
  return bound.map((item) => ({
    name: item.operation,
    description: '',
    sideEffect: item.side_effect,
  }));
}

/** 绑定行上的「需确认」：启用的操作全部要确认、部分要确认、都不用 */
export type ConfirmLevel = 'all' | 'some' | 'none';

export function confirmLevel(binding: ToolBindingOut): ConfirmLevel {
  const count = binding.operations.filter((item) => item.requires_confirmation).length;
  if (count === 0) {
    return 'none';
  }
  return count === binding.operations.length ? 'all' : 'some';
}

/** 工具停用、吊销后绑定不能再勾上（已勾上的可以取消） */
export function toolUsable(binding: ToolBindingOut): boolean {
  return binding.tool.status === 'enabled';
}

/** 有短词文案的不可用原因（locales/agentTools 的 operationStatus），其余的显示「不可用」 */
const STATUS_CODES: ReadonlySet<string> = new Set<UnavailableCode>([
  'TOOL_DISABLED',
  'TOOL_REVOKED',
  'TOOL_OPERATION_PENDING_REVIEW',
  'TOOL_OPERATION_REMOVED',
  'CREDENTIAL_NOT_FOUND',
  'FUNCTION_CONFIG_MISSING',
  'PACKAGE_CONFIG_MISSING',
]);

/** 操作不可用的状态短词的文案键 */
export function operationStatusKey(code: string | null | undefined): string {
  const known = code !== null && code !== undefined && STATUS_CODES.has(code);
  return `agentTools.operationStatus.${known ? code : 'unavailable'}`;
}

/** 绑了工具时，模型要能调用工具（admin-agent-v1.md 第 3.3 节「模型」）：ModelField 按它过滤 */
export function modelCapabilityFor(
  bindingIds: readonly string[] | null | undefined,
): ModelCapability | undefined {
  return bindingIds && bindingIds.length > 0 ? 'tool_call' : undefined;
}

/** 绑定列表的一行 */
export interface BindingListRow {
  id: string;
  /** 列表里没有（已删除、空串）时为 null */
  binding: ToolBindingOut | null;
  /** 在 tool_binding_ids 里的下标；没勾上为 -1 */
  position: number;
}

function firstPositions(selected: readonly string[]): Map<string, number> {
  const first = new Map<string, number>();
  selected.forEach((id, index) => {
    if (!first.has(id)) {
      first.set(id, index);
    }
  });
  return first;
}

/**
 * 绑定列表的行：这个智能体的绑定按原顺序，勾上的带着在 tool_binding_ids 里的下标（重复时取第一个）；
 * tool_binding_ids 里列表没有的（已删除、空串）和重复的各占一行排在最后，好让问题对上、能取消勾选。
 * 列表还没拉回来时不列后者（还分不出是不是已删除）。
 */
export function bindingRows(
  loaded: readonly ToolBindingOut[],
  selected: readonly string[],
  ready: boolean,
): BindingListRow[] {
  const byId = new Map(loaded.map((binding) => [binding.id, binding]));
  const first = firstPositions(selected);
  const listed = loaded.map((binding) => ({
    id: binding.id,
    binding,
    position: first.get(binding.id) ?? -1,
  }));
  if (!ready) {
    return listed;
  }
  const extra = selected
    .map((id, position) => ({ id, binding: byId.get(id) ?? null, position }))
    .filter((row) => row.binding === null || first.get(row.id) !== row.position);
  return [...listed, ...extra];
}
