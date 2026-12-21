import type { EvalCaseIn, EvalCaseOut, HitOut } from '@/api/knowledgeRetrieval';

/** 用例弹窗里已选的期望段落：label 是给人看的名称，stale 表示段落已失效（文档被删或重建） */
export interface PickedParagraph {
  id: string;
  label: string;
  stale: boolean;
}

const SHORT_ID_LENGTH = 8;
const SNIPPET_LENGTH = 24;

/** 段落名称：文档名 · 最近一级标题（没有标题时取正文开头） */
export function paragraphLabel(hit: HitOut): string {
  const heading = hit.title_path.at(-1) ?? hit.content.slice(0, SNIPPET_LENGTH);
  return `${hit.document_name} · ${heading}`;
}

/** 编辑已有用例时只知道段落 id：先显示短 id，搜到对应段落后再换成名称 */
export function pickedFromCase(evalCase: EvalCaseOut | undefined): PickedParagraph[] {
  if (!evalCase) {
    return [];
  }
  const stale = new Set(evalCase.stale_paragraph_ids);
  return evalCase.expected_paragraph_ids.map((id) => ({
    id,
    label: `#${id.slice(0, SHORT_ID_LENGTH)}`,
    stale: stale.has(id),
  }));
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
