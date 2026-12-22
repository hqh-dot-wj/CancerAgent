import type {
  CatalogOperationOut,
  ReviewStatus,
  SyncStatus,
  ToolReferenceOut,
  ToolStatus,
} from '@/api/tools';
import type { StatusTone } from '@/components/common/types';

/**
 * 工具和操作的显示状态（docs/design/toolhub-v1.md 12.2、12.4），列表、详情、抽屉共用。
 * 文案：工具 tools.state.<状态>，操作 tools.operations.state.<状态>。
 */

/** 工具：已启用但最近一次同步失败的显示「连接失败」 */
export type ToolState = 'ok' | 'disabled' | 'revoked' | 'failed';

export const TOOL_STATE_TONES: Readonly<Record<ToolState, StatusTone>> = {
  ok: 'success',
  disabled: 'info',
  revoked: 'danger',
  failed: 'danger',
};

/** 列表筛选的取值（接口的 status），按界面上的顺序 */
export const TOOL_STATUSES: readonly ToolStatus[] = ['enabled', 'disabled', 'revoked'];

/** ElTableColumn 收集列定义时会拿空行调插槽，那时没有状态，返回 undefined */
export function toolState(tool: {
  status?: ToolStatus;
  sync_status?: SyncStatus;
}): ToolState | undefined {
  if (tool.status === undefined) {
    return undefined;
  }
  if (tool.status === 'enabled') {
    return tool.sync_status === 'failed' ? 'failed' : 'ok';
  }
  return tool.status;
}

/** 操作：已移除优先，其次是被管理员停用，再看复核状态 */
export type OperationState = 'available' | 'pending' | 'changed' | 'removed' | 'disabled';

export const OPERATION_STATE_TONES: Readonly<Record<OperationState, StatusTone>> = {
  available: 'success',
  pending: 'warning',
  changed: 'warning',
  removed: 'info',
  disabled: 'info',
};

type OperationFlags = Partial<Pick<CatalogOperationOut, 'review_status' | 'enabled'>>;

export function operationState(op: OperationFlags): OperationState | undefined {
  if (op.review_status === undefined) {
    return undefined;
  }
  if (op.review_status === 'removed') {
    return 'removed';
  }
  if (op.enabled === false) {
    return 'disabled';
  }
  return op.review_status === 'approved' ? 'available' : op.review_status;
}

/** 新出现的、复核后定义又变了的，可以在抽屉里复核（停用着的也可以，复核时一并启用） */
export function reviewable(status: ReviewStatus | undefined): boolean {
  return status === 'pending' || status === 'changed';
}

/** 当前线上版本用到这个工具的智能体数（停用的确认框用） */
export function agentsInUse(references: readonly ToolReferenceOut[]): number {
  return new Set(references.filter((item) => item.in_use).map((item) => item.agent_id)).size;
}

/** 绑定了这个工具的智能体数，不管线上版本用没用（改凭据范围的确认框用） */
export function agentsBound(references: readonly ToolReferenceOut[]): number {
  return new Set(references.map((item) => item.agent_id)).size;
}
