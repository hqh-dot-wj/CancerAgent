import { ProblemDetailError, problemCode } from '@agent-platform/api-client';
import {
  duplicateDocumentId,
  Sha256UnavailableError,
  StorageUploadError,
  UPLOAD_EXTENSIONS,
} from '@/api/knowledgeDocuments';
import { problemMessage } from '@/api/problem';
import { i18n } from '@/plugins/i18n';

/**
 * 上传队列里一行失败的原因。存的是原因而不是文案，切换语言后按新语言显示。
 * - message：前端自己判断的（类型不支持、空文件、取不到 crypto.subtle、读不了文件），key 是文案键；
 * - storage：存储拒绝或连不上（status 为 0）；
 * - problem：接口错误，按错误码文案显示。
 */
export type UploadFailure =
  | { kind: 'message'; key: string }
  | { kind: 'storage'; status: number }
  | { kind: 'problem'; error: unknown };

const DUPLICATE_CODE = 'DOCUMENT_DUPLICATE';

/** 重试也不会成功的接口错误：重复、类型不支持、文件过大、库在删除 */
const FINAL_CODES: ReadonlySet<string> = new Set([
  DUPLICATE_CODE,
  'UNSUPPORTED_FILE_TYPE',
  'FILE_TOO_LARGE',
  'KNOWLEDGE_BASE_DELETING',
]);

/** 前端判断的失败里，只有读文件失败值得重试（文件被占用、权限变化） */
const RETRYABLE_KEYS: ReadonlySet<string> = new Set(['kbDocuments.queue.readFailed']);

function extensionOf(name: string): string {
  const dot = name.lastIndexOf('.');
  return dot === -1 ? '' : name.slice(dot).toLowerCase();
}

/** 加入队列前的预检：扩展名不在 UPLOAD_EXTENSIONS 里、空文件，直接失败不发请求 */
export function precheck(file: File): UploadFailure | undefined {
  if (!UPLOAD_EXTENSIONS.includes(extensionOf(file.name))) {
    return { kind: 'message', key: 'errors.UNSUPPORTED_FILE_TYPE' };
  }
  if (file.size === 0) {
    return { kind: 'message', key: 'kbDocuments.queue.emptyFile' };
  }
  return undefined;
}

export function toFailure(error: unknown): UploadFailure {
  if (error instanceof Sha256UnavailableError) {
    return { kind: 'message', key: 'kbDocuments.queue.sha256Unavailable' };
  }
  if (error instanceof StorageUploadError) {
    return { kind: 'storage', status: error.status };
  }
  // file.arrayBuffer() 读不了文件（被移走、被占用）时抛 DOMException
  if (error instanceof DOMException) {
    return { kind: 'message', key: 'kbDocuments.queue.readFailed' };
  }
  return { kind: 'problem', error };
}

export function failureMessage(failure: UploadFailure): string {
  const { t } = i18n.global;
  if (failure.kind === 'message') {
    return t(failure.key);
  }
  if (failure.kind === 'storage') {
    return failure.status === 0
      ? t('kbDocuments.queue.storageUnreachable')
      : t('kbDocuments.queue.storageRejected', { status: failure.status });
  }
  return problemMessage(failure.error);
}

export function canRetry(failure: UploadFailure): boolean {
  if (failure.kind === 'message') {
    return RETRYABLE_KEYS.has(failure.key);
  }
  return failure.kind === 'storage' || !FINAL_CODES.has(problemCode(failure.error) ?? '');
}

/** 409 DOCUMENT_DUPLICATE 时已有文档的 id，用来打开它的详情 */
export function duplicateOf(failure: UploadFailure | undefined): string | undefined {
  if (failure?.kind !== 'problem' || problemCode(failure.error) !== DUPLICATE_CODE) {
    return undefined;
  }
  const { error } = failure;
  return error instanceof ProblemDetailError
    ? duplicateDocumentId(error.problem.detail)
    : undefined;
}
