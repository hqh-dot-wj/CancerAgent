import { problemCode } from '@agent-platform/api-client';
import { computed, getCurrentScope, onScopeDispose, reactive } from 'vue';
import {
  completeUpload,
  createUpload,
  deleteDocument,
  type DocumentOut,
  fileSha256,
  type UploadTicketOut,
  uploadToStorage,
} from '@/api/knowledgeDocuments';
import { canRetry, precheck, toFailure, type UploadFailure } from './uploadFailure';

/** 同时最多传几个文件 */
export const MAX_PARALLEL_UPLOADS = 2;
/** 全部传完多久后收起已提交的行 */
export const QUEUE_COLLAPSE_MS = 3000;

/** 一行的进度：等待 → 计算指纹 → 上传中（含登记和提交）→ 已提交；任一步失败为 failed */
export type UploadPhase = 'waiting' | 'hashing' | 'uploading' | 'submitted' | 'failed';

export interface UploadTask {
  readonly key: number;
  readonly file: File;
  phase: UploadPhase;
  /** 传到存储的比例，0 到 1 */
  progress: number;
  failure?: UploadFailure;
  /** 以下是重试时接着做用的：已算好的指纹、已登记的文档和直传表单、文件是否已完整传到存储 */
  sha256?: string;
  documentId?: string;
  ticket?: UploadTicketOut;
  stored: boolean;
}

export interface UploadQueueOptions {
  kbId: () => string;
  /** 一个文件提交成功（文档进入解析）后调用 */
  onSubmitted?: (document: DocumentOut) => void;
}

/** 响应式的上传队列（不要解构，直接用 queue.tasks、queue.pending） */
export interface UploadQueue {
  readonly tasks: readonly UploadTask[];
  /** 还有没传完的（等待、计算指纹、上传中） */
  readonly pending: boolean;
  add(files: Iterable<File>): void;
  /** 失败且值得重试的行从失败的那一步接着做 */
  retry(task: UploadTask): void;
  /** 移走一行已结束的 */
  remove(task: UploadTask): void;
}

interface QueueState {
  readonly tasks: UploadTask[];
  readonly options: UploadQueueOptions;
  seq: number;
  running: number;
  disposed: boolean;
  collapseTimer?: ReturnType<typeof setTimeout>;
}

const PENDING_PHASES: ReadonlySet<UploadPhase> = new Set(['waiting', 'hashing', 'uploading']);

/** 与后端 UploadCreateIn.mime_type 的格式一致；浏览器给的类型不合格（或为空）时不传，由后端按扩展名猜 */
const MIME_PATTERN = /^[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*\/[A-Za-z0-9][A-Za-z0-9!#$&^_.+-]*$/;

function mimeOf(file: File): string | null {
  return MIME_PATTERN.test(file.type) ? file.type : null;
}

function anyPending(tasks: readonly UploadTask[]): boolean {
  return tasks.some((task) => PENDING_PHASES.has(task.phase));
}

interface Registered {
  documentId: string;
  ticket: UploadTicketOut;
}

/** 已登记、且表单没过期或文件已经传上去时沿用；否则要重新登记 */
function usableTicket(task: UploadTask): Registered | undefined {
  const { documentId, ticket } = task;
  if (documentId && ticket && (task.stored || Date.parse(ticket.expires_at) > Date.now())) {
    return { documentId, ticket };
  }
  return undefined;
}

/**
 * 重新登记前删掉自己上次登记的那行：它还是「上传中」，占着同一个指纹，
 * 不删的话后端按重复返回 409，要等巡检（有效期再加 1 小时）清掉才能再传。已被清掉时忽略 404
 */
async function releaseStale(kbId: string, task: UploadTask): Promise<void> {
  const stale = task.documentId;
  if (!stale) {
    return;
  }
  try {
    await deleteDocument(kbId, stale);
  } catch (error) {
    if (problemCode(error) !== 'DOCUMENT_NOT_FOUND') {
      throw error;
    }
  }
  task.documentId = undefined;
  task.ticket = undefined;
}

async function register(kbId: string, task: UploadTask): Promise<Registered> {
  if (!task.sha256) {
    task.phase = 'hashing';
    task.sha256 = await fileSha256(task.file);
  }
  task.phase = 'uploading';
  const reusable = usableTicket(task);
  if (reusable) {
    return reusable;
  }
  await releaseStale(kbId, task);
  const created = await createUpload(kbId, {
    filename: task.file.name,
    size_bytes: task.file.size,
    sha256: task.sha256,
    mime_type: mimeOf(task.file),
  });
  task.documentId = created.document.id;
  task.ticket = created.upload;
  task.stored = false;
  return { documentId: created.document.id, ticket: created.upload };
}

async function store(task: UploadTask, ticket: UploadTicketOut): Promise<void> {
  if (task.stored) {
    return;
  }
  task.progress = 0;
  await uploadToStorage(ticket, task.file, {
    onProgress: (ratio) => {
      task.progress = ratio;
    },
  });
  task.stored = true;
}

function fail(task: UploadTask, error: unknown): void {
  const code = problemCode(error);
  // 后端没核对上文件大小：下次重试要重新传文件，不能只再提交一次
  if (code === 'UPLOAD_INCOMPLETE') {
    task.stored = false;
  }
  // 超过了提交的宽限期，这一行不能再提交：下次重试删掉它重新登记
  if (code === 'DOCUMENT_STATE_CONFLICT') {
    task.stored = false;
    task.ticket = undefined;
  }
  task.failure = toFailure(error);
  task.phase = 'failed';
}

/** 没有在传的了、且有已提交的行时，过一会儿把已提交的收起；失败的行留着等处理 */
function scheduleCollapse(state: QueueState): void {
  clearTimeout(state.collapseTimer);
  state.collapseTimer = undefined;
  if (state.disposed || anyPending(state.tasks)) {
    return;
  }
  if (!state.tasks.some((task) => task.phase === 'submitted')) {
    return;
  }
  state.collapseTimer = setTimeout(() => {
    const kept = state.tasks.filter((task) => task.phase !== 'submitted');
    state.tasks.splice(0, state.tasks.length, ...kept);
  }, QUEUE_COLLAPSE_MS);
}

async function runTask(state: QueueState, task: UploadTask): Promise<void> {
  // 同步改掉 waiting：startWaiting 的循环不会再选中它
  task.phase = task.sha256 ? 'uploading' : 'hashing';
  try {
    const kbId = state.options.kbId();
    const { documentId, ticket } = await register(kbId, task);
    await store(task, ticket);
    const document = await completeUpload(kbId, documentId);
    task.progress = 1;
    task.phase = 'submitted';
    task.failure = undefined;
    state.options.onSubmitted?.(document);
  } catch (error) {
    fail(task, error);
  } finally {
    state.running -= 1;
    startWaiting(state);
    scheduleCollapse(state);
  }
}

/** 按加入顺序启动等待中的行，直到占满 MAX_PARALLEL_UPLOADS；页签卸载后不再启动新的 */
function startWaiting(state: QueueState): void {
  for (const task of state.tasks) {
    if (state.disposed || state.running >= MAX_PARALLEL_UPLOADS) {
      return;
    }
    if (task.phase === 'waiting') {
      state.running += 1;
      void runTask(state, task);
    }
  }
}

function addFiles(state: QueueState, files: Iterable<File>): void {
  for (const file of files) {
    state.seq += 1;
    const failure = precheck(file);
    const phase: UploadPhase = failure ? 'failed' : 'waiting';
    state.tasks.push({ key: state.seq, file, phase, progress: 0, failure, stored: false });
  }
  startWaiting(state);
  scheduleCollapse(state);
}

function retryTask(state: QueueState, task: UploadTask): void {
  if (task.phase !== 'failed' || (task.failure && !canRetry(task.failure))) {
    return;
  }
  task.phase = 'waiting';
  task.failure = undefined;
  startWaiting(state);
  scheduleCollapse(state);
}

function removeTask(state: QueueState, task: UploadTask): void {
  const index = state.tasks.indexOf(task);
  if (index !== -1 && !PENDING_PHASES.has(task.phase)) {
    state.tasks.splice(index, 1);
  }
}

/**
 * 文档直传队列：算 sha256 → createUpload 登记并拿表单 → uploadToStorage 直传 → completeUpload。
 * 还有没传完的时，关闭或刷新页面会弹出浏览器原生的离开提示（beforeunload）。
 * 所在组件卸载后不再启动等待中的行；已在传的继续传完，免得文档停在上传中。
 * @example
 * const queue = useUploadQueue({ kbId: () => props.kb.id, onSubmitted: () => list.reload() });
 * <input type="file" multiple @change="queue.add(input.files)" />
 */
export function useUploadQueue(options: UploadQueueOptions): UploadQueue {
  const state: QueueState = {
    tasks: reactive<UploadTask[]>([]),
    options,
    seq: 0,
    running: 0,
    disposed: false,
  };
  const pending = computed(() => anyPending(state.tasks));

  function guardUnload(event: BeforeUnloadEvent): void {
    if (pending.value) {
      event.preventDefault();
      // 旧版浏览器要求设置 returnValue 才弹提示
      event.returnValue = '';
    }
  }

  window.addEventListener('beforeunload', guardUnload);
  if (getCurrentScope()) {
    onScopeDispose(() => {
      state.disposed = true;
      clearTimeout(state.collapseTimer);
      window.removeEventListener('beforeunload', guardUnload);
    });
  }
  return reactive({
    tasks: state.tasks,
    pending,
    add: (files: Iterable<File>) => addFiles(state, files),
    retry: (task: UploadTask) => retryTask(state, task),
    remove: (task: UploadTask) => removeTask(state, task),
  });
}
