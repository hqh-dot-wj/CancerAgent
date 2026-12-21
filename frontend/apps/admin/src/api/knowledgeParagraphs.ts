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
