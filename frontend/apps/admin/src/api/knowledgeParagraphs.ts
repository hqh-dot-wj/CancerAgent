import type { components } from '@agent-platform/api-client';
import { api } from './client';
import { kbPath } from './knowledge';
import type { ParagraphOut } from './knowledgeDocuments';

type Schemas = components['schemas'];

export type ParagraphCreateIn = Schemas['ParagraphCreateIn'];
export type ParagraphUpdateIn = Schemas['ParagraphUpdateIn'];
export type ParagraphQuestionOut = Schemas['ParagraphQuestionOut'];
export type ParagraphQuestionsGenerateIn = Schemas['ParagraphQuestionsGenerateIn'];
export type ParagraphQuestionsGeneratedOut = Schemas['ParagraphQuestionsGeneratedOut'];

/** 单条关联问法的长度上限，和后端 schemas/paragraphs.py 的 MAX_QUESTION_LENGTH 一致 */
export const PARAGRAPH_QUESTION_MAX_LENGTH = 300;

export interface ParagraphRef {
  kbId: string;
  documentId: string;
  paragraphId: string;
}

function paragraphsPath(kbId: string, documentId: string, suffix = ''): string {
  return kbPath(kbId, `/documents/${encodeURIComponent(documentId)}/paragraphs${suffix}`);
}

function paragraphPath(ref: ParagraphRef, suffix = ''): string {
  return paragraphsPath(
    ref.kbId,
    ref.documentId,
    `/${encodeURIComponent(ref.paragraphId)}${suffix}`,
  );
}

export function createParagraph(
  kbId: string,
  documentId: string,
  body: ParagraphCreateIn,
): Promise<ParagraphOut> {
  return api.request<ParagraphOut>(paragraphsPath(kbId, documentId), { method: 'POST', body });
}

/** 当前在线版本的单个段落（要 view）；文档重建后旧版本的段落返回 404 PARAGRAPH_NOT_FOUND */
export function getParagraph(ref: ParagraphRef, signal?: AbortSignal): Promise<ParagraphOut> {
  return api.request<ParagraphOut>(paragraphPath(ref), { signal });
}

export function updateParagraph(ref: ParagraphRef, body: ParagraphUpdateIn): Promise<ParagraphOut> {
  return api.request<ParagraphOut>(paragraphPath(ref), { method: 'PATCH', body });
}

export async function deleteParagraph(ref: ParagraphRef): Promise<void> {
  await api.request<unknown>(paragraphPath(ref), { method: 'DELETE' });
}

export function listParagraphQuestions(
  ref: ParagraphRef,
  signal?: AbortSignal,
): Promise<ParagraphQuestionOut[]> {
  return api.request<ParagraphQuestionOut[]>(paragraphPath(ref, '/questions'), { signal });
}

export function addParagraphQuestions(
  ref: ParagraphRef,
  questions: string[],
): Promise<ParagraphQuestionOut[]> {
  return api.request<ParagraphQuestionOut[]>(paragraphPath(ref, '/questions'), {
    method: 'POST',
    body: { questions },
  });
}

export function generateParagraphQuestions(
  ref: ParagraphRef,
  body: ParagraphQuestionsGenerateIn,
): Promise<ParagraphQuestionsGeneratedOut> {
  return api.request<ParagraphQuestionsGeneratedOut>(paragraphPath(ref, '/questions/generate'), {
    method: 'POST',
    body,
  });
}

export async function deleteParagraphQuestion(ref: ParagraphRef, chunkId: string): Promise<void> {
  await api.request<unknown>(paragraphPath(ref, `/questions/${encodeURIComponent(chunkId)}`), {
    method: 'DELETE',
  });
}
