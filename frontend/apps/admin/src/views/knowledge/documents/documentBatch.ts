import type { DocumentBatchOut, DocumentOut } from '@/api/knowledgeDocuments';

/** 要填内容的三种批量操作 */
export type BatchInputAction = 'add_tags' | 'remove_tags' | 'set_expires';

/** 一个没处理成的文档：名称取自提交时的勾选，code 是 DOCUMENT_STATE_CONFLICT 等错误码 */
export interface BatchFailure {
  id: string;
  name: string;
  code: string;
}

type Row = Pick<DocumentOut, 'id' | 'name'>;

export function batchFailures(result: DocumentBatchOut, rows: readonly Row[]): BatchFailure[] {
  const names = new Map(rows.map((row) => [row.id, row.name]));
  return result.failed.map((item) => ({
    id: item.document_id,
    name: names.get(item.document_id) ?? item.document_id,
    code: item.code,
  }));
}

/** 当前勾选的正是这批没处理成的文档（批量之后表格只留下它们） */
export function selectsExactly(
  selection: readonly Row[],
  failures: readonly BatchFailure[],
): boolean {
  if (failures.length === 0 || failures.length !== selection.length) {
    return false;
  }
  const ids = new Set(selection.map((row) => row.id));
  return failures.every((item) => ids.has(item.id));
}

/** 选中文档上已有的标签，去重，保持先后 */
export function tagsOf(rows: readonly Pick<DocumentOut, 'tags'>[]): string[] {
  return [...new Set(rows.flatMap((row) => row.tags ?? []))];
}
