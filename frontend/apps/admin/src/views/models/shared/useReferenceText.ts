import { useI18n } from 'vue-i18n';
import type { ReferenceKind, ReferenceOut } from '@/api/modelHub';

/**
 * 引用列表的文案：引用方的类别、字段名，以及确认框里的「2 个知识库、1 条路由」。
 * 同一个引用方引用了多处（如一个知识库的 OCR 与图片理解都选了它）只算一个。
 */

/** 列表与计数都按这个顺序：知识库最常见，排最前，智能体其次 */
export const REFERENCE_KINDS: readonly ReferenceKind[] = [
  'knowledge_base',
  'agent',
  'route',
  'embedding_space',
  'model',
  'space_migration',
  'config',
];

/** 每类引用方各有几个，只列有的类别，按 REFERENCE_KINDS 排 */
export function referenceCounts(items: readonly ReferenceOut[]): [ReferenceKind, number][] {
  const owners = new Map<ReferenceKind, Set<string>>();
  for (const item of items) {
    const ids = owners.get(item.kind) ?? new Set<string>();
    ids.add(item.id);
    owners.set(item.kind, ids);
  }
  return REFERENCE_KINDS.flatMap((kind) => {
    const size = owners.get(kind)?.size ?? 0;
    return size > 0 ? [[kind, size] as [ReferenceKind, number]] : [];
  });
}

/** 列表按类别、再按名称排 */
export function sortedReferences(items: readonly ReferenceOut[]): ReferenceOut[] {
  const rank = (kind: ReferenceKind): number => REFERENCE_KINDS.indexOf(kind);
  return [...items].sort((a, b) => rank(a.kind) - rank(b.kind) || a.label.localeCompare(b.label));
}

export function useReferenceText() {
  const { t, te } = useI18n();

  /** 「3 个模型」：数量 + 单位（英文按数量取单复数） */
  function countText(unit: string, n: number): string {
    return t('models.references.count', { n, unit: t(`models.references.unit.${unit}`, n) });
  }

  function joined(parts: readonly string[]): string {
    return parts.join(t('models.references.separator'));
  }

  /** 「2 个知识库、1 条路由」；没有引用时为空串 */
  function summary(items: readonly ReferenceOut[]): string {
    return joined(referenceCounts(items).map(([kind, n]) => countText(kind, n)));
  }

  function kindLabel(kind: ReferenceKind): string {
    return t(`models.references.kind.${kind}`);
  }

  /** 已知的字段给中文名；后端新加的字段原样显示 */
  function fieldLabel(field: string): string {
    const key = `models.references.field.${field}`;
    return te(key) ? t(key) : field;
  }

  return { countText, joined, summary, kindLabel, fieldLabel };
}
