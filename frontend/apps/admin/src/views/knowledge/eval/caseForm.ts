import type {
  EvalCaseIn,
  EvalCaseOut,
  ExpectedParagraphOut,
  HitOut,
} from '@/api/knowledgeRetrieval';

/** 用例弹窗里已选的期望段落：label 是给人看的名称，stale 表示段落已失效（文档被删或重建） */
export interface PickedParagraph {
  id: string;
  label: string;
  stale: boolean;
}

const SNIPPET_LENGTH = 24;
const TITLE_SEPARATOR = ' / ';

/** 段落名称：文档名 · 最近一级标题（没有标题时取正文开头） */
export function paragraphLabel(hit: HitOut): string {
  const heading = hit.title_path.at(-1) ?? hit.content.slice(0, SNIPPET_LENGTH);
  return `${hit.document_name} · ${heading}`;
}

/** 期望段落的名称：文档名 · 标题路径（没有标题时只写文档名） */
export function paragraphName(
  paragraph: Pick<ExpectedParagraphOut, 'document_name' | 'title_path'>,
): string {
  const path = paragraph.title_path.join(TITLE_SEPARATOR);
  return path ? `${paragraph.document_name} · ${path}` : paragraph.document_name;
}

/**
 * 编辑已有用例：名称取自 expected_paragraphs（文档名 · 最近一级标题）；
 * 已失效的段落不在里面，统一叫 staleLabel（如「已失效的段落」）。
 */
export function pickedFromCase(
  evalCase: EvalCaseOut | undefined,
  staleLabel: string,
): PickedParagraph[] {
  if (!evalCase) {
    return [];
  }
  const stale = new Set(evalCase.stale_paragraph_ids);
  const known = new Map((evalCase.expected_paragraphs ?? []).map((item) => [item.id, item]));
  return evalCase.expected_paragraph_ids.map((id) => {
    const found = known.get(id);
    const heading = found?.title_path.at(-1) ?? found?.snippet.slice(0, SNIPPET_LENGTH);
    const label = found ? `${found.document_name} · ${heading}` : staleLabel;
    return { id, label, stale: stale.has(id) || !found };
  });
}

export function togglePicked(
  picked: readonly PickedParagraph[],
  hit: HitOut,
  checked: boolean,
): PickedParagraph[] {
  const rest = picked.filter((item) => item.id !== hit.paragraph_id);
  return checked
    ? [...rest, { id: hit.paragraph_id, label: paragraphLabel(hit), stale: false }]
    : rest;
}

/** 搜到的结果里有已选的段落时，给它们换上名称；能搜到说明段落还有效 */
export function relabel(
  picked: readonly PickedParagraph[],
  hits: readonly HitOut[],
): PickedParagraph[] {
  const found = new Map(hits.map((hit) => [hit.paragraph_id, hit]));
  return picked.map((item) => {
    const hit = found.get(item.id);
    return hit ? { id: item.id, label: paragraphLabel(hit), stale: false } : item;
  });
}

export function casePayload(question: string, picked: readonly PickedParagraph[]): EvalCaseIn {
  return { question: question.trim(), expected_paragraph_ids: picked.map((item) => item.id) };
}
