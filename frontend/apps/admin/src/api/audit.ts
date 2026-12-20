import type { components, DownloadedFile, operations } from '@agent-platform/api-client';
import type { CursorPage } from '@/composables/useCursorList';
import { api, download } from './client';
import { toCursorPage } from './page';

export type AuditLogOut = components['schemas']['AuditLogOut'];
export type AuditOutcome = components['schemas']['AuditOutcome'];
export type AuditActorType = components['schemas']['ActorType'];

type ListOperation = operations['list_audit_logs_endpoint_api_admin_v1_audit_logs_get'];
type ExportOperation = operations['export_audit_logs_api_admin_v1_audit_logs_export_get'];
type AuditLogPage = components['schemas']['CursorPage_AuditLogOut_'];

/** 列表筛选：actor 为姓名（模糊）或 id（精确）；时间范围 [since, until)，带时区的 ISO 8601 */
export type AuditLogFilters = NonNullable<ExportOperation['parameters']['query']>;

export type AuditLogListQuery = NonNullable<ListOperation['parameters']['query']>;

const LOGS_PATH = '/admin/v1/audit/logs';
const EXPORT_PATH = '/admin/v1/audit/logs/export';

/** 按时间倒序翻页查审计日志（要 audit.log.read） */
export async function listAuditLogs(
  query: AuditLogListQuery,
  signal?: AbortSignal,
): Promise<CursorPage<AuditLogOut>> {
  const page = await api.request<AuditLogPage>(LOGS_PATH, { query, signal });
  return toCursorPage(page);
}

/** 按筛选导出 CSV（要 audit.log.export；最多 50000 行，超出静默截断） */
export function exportAuditLogs(filters: AuditLogFilters): Promise<DownloadedFile> {
  return download(EXPORT_PATH, { query: filters, accept: 'text/csv, application/problem+json' });
}
