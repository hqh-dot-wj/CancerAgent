import { joinSentences } from '@/components/grant/rules';
import type { Translator } from './parseReportFormat';

/** 重建菜单的两项：只重新分块和向量化 / 从原文件重新解析 */
export type ReindexCommand = 'rechunk' | 'reparse';

export function isReindexCommand(command: unknown): command is ReindexCommand {
  return command === 'rechunk' || command === 'reparse';
}

export interface ReindexContext {
  /** 文档名 */
  name: string;
  /** 改过、删过的段落数（manualEditCount） */
  manual: number;
  /** 知识库开了图片理解：重新解析要提到视觉模型的费用 */
  describesFigures: boolean;
}

/**
 * 重建前的确认文案（knowledge-admin-v2.md 第 4 节、第 5.2 节）：
 * - 重新解析一律确认，写 OCR（和视觉模型）的费用；有手工修改时再写会被覆盖的后果；
 * - 重新分块只在有手工修改时确认；没有时返回 undefined，直接执行。
 */
export function reindexConfirmMessage(
  command: ReindexCommand,
  context: ReindexContext,
  i18n: Translator,
): string | undefined {
  const named = { name: context.name, n: context.manual };
  if (command === 'rechunk') {
    return context.manual > 0 ? i18n.t('kbDocuments.confirm.rechunk', named) : undefined;
  }
  const key = context.describesFigures ? 'reparseFigures' : 'reparse';
  const base = i18n.t(`kbDocuments.confirm.${key}`, named);
  return context.manual > 0
    ? joinSentences([base, i18n.t('kbDocuments.confirm.manualEdits', named)])
    : base;
}
