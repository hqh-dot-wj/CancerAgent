import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { effectScope, type EffectScope } from 'vue';
import {
  completeUpload,
  createUpload,
  deleteDocument,
  type DocumentOut,
  fileSha256,
  Sha256UnavailableError,
  StorageUploadError,
  type UploadCreatedOut,
  uploadToStorage,
} from '@/api/knowledgeDocuments';
import { canRetry, duplicateOf, failureMessage } from './uploadFailure';
import {
  MAX_PARALLEL_UPLOADS,
  QUEUE_COLLAPSE_MS,
  type UploadQueue,
  type UploadTask,
  useUploadQueue,
} from './useUploadQueue';

vi.mock('@/api/knowledgeDocuments', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/api/knowledgeDocuments')>()),
  fileSha256: vi.fn(),
  createUpload: vi.fn(),
  uploadToStorage: vi.fn(),
  completeUpload: vi.fn(),
  deleteDocument: vi.fn(),
}));

const SHA = 'f'.repeat(64);
const EXISTING = '0193f5d2-7c1e-7a00-8000-000000000001';
const HOUR_MS = 3_600_000;

function doc(id: string, patch: Partial<DocumentOut> = {}): DocumentOut {
  return { id, kb_id: 'kb1', name: `${id}.txt`, status: 'uploading', ...patch } as DocumentOut;
}

function created(id: string, expiresInMs = HOUR_MS): UploadCreatedOut {
  return {
    document: doc(id),
    upload: {
      url: 'https://storage.example/bucket',
      fields: { key: `raw/${id}` },
      expires_at: new Date(Date.now() + expiresInMs).toISOString(),
    },
  };
}

function textFile(name = 'notes.txt', body = 'hello'): File {
  return new File([body], name, { type: 'text/plain' });
}

function problem(status: number, code: string, detail = ''): ProblemDetailError {
  return new ProblemDetailError({ type: 'about:blank', title: code, status, code, detail });
}

function deferred<T = void>() {
  let resolve: (value: T) => void = () => undefined;
  const promise = new Promise<T>((done) => {
    resolve = done;
  });
  return { promise, resolve };
}

const scopes: EffectScope[] = [];

function setup(onSubmitted = vi.fn()): UploadQueue {
  const scope = effectScope();
  scopes.push(scope);
  return scope.run(() => useUploadQueue({ kbId: () => 'kb1', onSubmitted })) as UploadQueue;
}

function first(queue: UploadQueue): UploadTask {
  const task = queue.tasks[0];
  if (!task) {
    throw new Error('queue is empty');
  }
  return task;
}

async function settled(queue: UploadQueue, index = 0): Promise<UploadTask> {
  return vi.waitFor(() => {
    const task = queue.tasks[index];
    expect(['submitted', 'failed']).toContain(task?.phase);
    return task as UploadTask;
  });
}

describe('useUploadQueue', () => {
  beforeEach(() => {
    vi.mocked(fileSha256).mockReset().mockResolvedValue(SHA);
    vi.mocked(createUpload).mockReset().mockResolvedValue(created('d1'));
    vi.mocked(uploadToStorage).mockReset().mockResolvedValue();
    vi.mocked(completeUpload)
      .mockReset()
      .mockResolvedValue(doc('d1', { status: 'processing' }));
    vi.mocked(deleteDocument).mockReset().mockResolvedValue();
  });

  afterEach(() => {
    scopes.splice(0).forEach((scope) => scope.stop());
    vi.useRealTimers();
  });

  it('hashes, registers, uploads and completes a file, reporting each phase', async () => {
    const onSubmitted = vi.fn();
    const queue = setup(onSubmitted);
    const phases: string[] = [];
    vi.mocked(fileSha256).mockImplementation(async () => {
      phases.push(first(queue).phase);
      return SHA;
    });
    vi.mocked(uploadToStorage).mockImplementation(async (_ticket, _file, options) => {
      options?.onProgress?.(0.5);
      phases.push(`${first(queue).phase} ${first(queue).progress}`);
    });
    const registration = created('d1');
    vi.mocked(createUpload).mockResolvedValue(registration);
    const file = textFile();

    queue.add([file]);
    const task = await settled(queue);

    expect(task.phase).toBe('submitted');
    expect(phases).toEqual(['hashing', 'uploading 0.5']);
    expect(createUpload).toHaveBeenCalledWith('kb1', {
      filename: 'notes.txt',
      size_bytes: file.size,
      sha256: SHA,
      mime_type: 'text/plain',
    });
    expect(uploadToStorage).toHaveBeenCalledWith(
      registration.upload,
      file,
      expect.objectContaining({ onProgress: expect.any(Function) }),
    );
    expect(completeUpload).toHaveBeenCalledWith('kb1', 'd1');
    expect(onSubmitted).toHaveBeenCalledWith(doc('d1', { status: 'processing' }));
    expect(queue.pending).toBe(false);
  });

  it('leaves the MIME type to the backend when the browser gives none', async () => {
    const queue = setup();
    queue.add([new File(['x'], 'scan.tiff')]);
    await settled(queue);
    expect(vi.mocked(createUpload).mock.calls[0]?.[1].mime_type).toBeNull();
  });

  it('rejects unsupported and empty files before sending anything', async () => {
    const queue = setup();
    queue.add([textFile('setup.exe'), textFile('empty.txt', '')]);

    const [unsupported, empty] = queue.tasks;
    expect(unsupported?.phase).toBe('failed');
    expect(unsupported?.failure && failureMessage(unsupported.failure)).toBe('不支持的文件类型');
    expect(empty?.failure && failureMessage(empty.failure)).toBe('文件为空');
    expect(unsupported?.failure && canRetry(unsupported.failure)).toBe(false);
    expect(fileSha256).not.toHaveBeenCalled();
    expect(createUpload).not.toHaveBeenCalled();
  });

  it('marks a duplicate as existing and points at the document that is already there', async () => {
    vi.mocked(createUpload).mockRejectedValue(
      problem(409, 'DOCUMENT_DUPLICATE', `已有文档 ${EXISTING}`),
    );
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    expect(task.phase).toBe('failed');
    expect(task.failure && failureMessage(task.failure)).toBe('已存在');
    expect(duplicateOf(task.failure)).toBe(EXISTING);
    expect(task.failure && canRetry(task.failure)).toBe(false);
    expect(uploadToStorage).not.toHaveBeenCalled();
  });

  it('shows the error code text for files the backend refuses', async () => {
    vi.mocked(createUpload).mockRejectedValueOnce(problem(400, 'FILE_TOO_LARGE', '超过 200 MiB'));
    vi.mocked(createUpload).mockRejectedValueOnce(problem(400, 'UNSUPPORTED_FILE_TYPE'));
    const queue = setup();
    queue.add([textFile('big.pdf'), textFile('odd.pdf')]);
    const [big, odd] = [await settled(queue, 0), await settled(queue, 1)];

    expect(big.failure && failureMessage(big.failure)).toBe('文件过大');
    expect(odd.failure && failureMessage(odd.failure)).toBe('不支持的文件类型');
    expect(big.failure && canRetry(big.failure)).toBe(false);
  });

  it('explains that fingerprints need a secure context', async () => {
    vi.mocked(fileSha256).mockRejectedValue(new Sha256UnavailableError());
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    expect(task.failure && failureMessage(task.failure)).toBe(
      '当前地址不支持计算文件指纹，请用 HTTPS 访问',
    );
    expect(createUpload).not.toHaveBeenCalled();
  });

  it('reports storage rejections and retries the upload with the same form', async () => {
    vi.mocked(uploadToStorage).mockRejectedValueOnce(new StorageUploadError(403));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    expect(task.failure && failureMessage(task.failure)).toBe('存储拒绝了上传（403）');
    expect(task.failure && canRetry(task.failure)).toBe(true);
    expect(completeUpload).not.toHaveBeenCalled();

    queue.retry(task);
    await vi.waitFor(() => expect(task.phase).toBe('submitted'));
    expect(fileSha256).toHaveBeenCalledTimes(1);
    expect(createUpload).toHaveBeenCalledTimes(1);
    expect(uploadToStorage).toHaveBeenCalledTimes(2);
  });

  it('tells network or CORS failures apart from rejections', async () => {
    vi.mocked(uploadToStorage).mockRejectedValue(new StorageUploadError(0));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);
    expect(task.failure && failureMessage(task.failure)).toBe('无法连接存储服务');
  });

  it('registers again when the upload form has expired', async () => {
    vi.mocked(createUpload).mockResolvedValueOnce(created('d1', -1));
    vi.mocked(uploadToStorage).mockRejectedValueOnce(new StorageUploadError(403));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    queue.retry(task);
    await vi.waitFor(() => expect(task.phase).toBe('submitted'));
    expect(createUpload).toHaveBeenCalledTimes(2);
    // 先删掉上次登记、还占着指纹的那行，否则后端按重复拒绝
    expect(deleteDocument).toHaveBeenCalledWith('kb1', 'd1');
    expect(vi.mocked(deleteDocument).mock.invocationCallOrder[0]).toBeLessThan(
      vi.mocked(createUpload).mock.invocationCallOrder[1] ?? 0,
    );
  });

  it('only submits again when the form expired after the file was stored', async () => {
    vi.mocked(createUpload).mockResolvedValueOnce(created('d1', -1));
    vi.mocked(completeUpload).mockRejectedValueOnce(new TypeError('network'));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    queue.retry(task);
    await vi.waitFor(() => expect(task.phase).toBe('submitted'));
    expect(createUpload).toHaveBeenCalledTimes(1);
    expect(uploadToStorage).toHaveBeenCalledTimes(1);
    expect(deleteDocument).not.toHaveBeenCalled();
  });

  it('registers afresh when the submit grace period has passed', async () => {
    vi.mocked(completeUpload).mockRejectedValueOnce(problem(409, 'DOCUMENT_STATE_CONFLICT'));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    queue.retry(task);
    await vi.waitFor(() => expect(task.phase).toBe('submitted'));
    expect(deleteDocument).toHaveBeenCalledTimes(1);
    expect(createUpload).toHaveBeenCalledTimes(2);
    expect(uploadToStorage).toHaveBeenCalledTimes(2);
  });

  it('ignores a stale row that the sweeper already removed', async () => {
    vi.mocked(createUpload).mockResolvedValueOnce(created('d1', -1));
    vi.mocked(uploadToStorage).mockRejectedValueOnce(new StorageUploadError(403));
    vi.mocked(deleteDocument).mockRejectedValueOnce(problem(404, 'DOCUMENT_NOT_FOUND'));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);

    queue.retry(task);
    await vi.waitFor(() => expect(task.phase).toBe('submitted'));
    expect(createUpload).toHaveBeenCalledTimes(2);
  });

  it('uploads the file again when the backend could not find it in storage', async () => {
    vi.mocked(completeUpload).mockRejectedValueOnce(problem(409, 'UPLOAD_INCOMPLETE'));
    const queue = setup();
    queue.add([textFile()]);
    const task = await settled(queue);
    expect(task.failure && failureMessage(task.failure)).toBe('文件还没有上传完成');

    queue.retry(task);
    await vi.waitFor(() => expect(task.phase).toBe('submitted'));
    expect(uploadToStorage).toHaveBeenCalledTimes(2);
    expect(completeUpload).toHaveBeenCalledTimes(2);
  });

  it(`runs at most ${MAX_PARALLEL_UPLOADS} uploads at a time`, async () => {
    const uploads = [deferred(), deferred(), deferred()];
    uploads.forEach((upload) => vi.mocked(uploadToStorage).mockReturnValueOnce(upload.promise));
    const queue = setup();
    queue.add([textFile('a.txt'), textFile('b.txt'), textFile('c.txt')]);

    await vi.waitFor(() => expect(uploadToStorage).toHaveBeenCalledTimes(MAX_PARALLEL_UPLOADS));
    await new Promise((resolve) => setTimeout(resolve, 0));
    expect(uploadToStorage).toHaveBeenCalledTimes(MAX_PARALLEL_UPLOADS);
    expect(queue.tasks.map((task) => task.phase)).toEqual(['uploading', 'uploading', 'waiting']);

    uploads[0]?.resolve();
    await vi.waitFor(() => expect(uploadToStorage).toHaveBeenCalledTimes(3));
    uploads[1]?.resolve();
    uploads[2]?.resolve();
    await vi.waitFor(() => expect(queue.pending).toBe(false));
  });

  it('asks the browser to confirm leaving while files are still uploading', async () => {
    const upload = deferred();
    vi.mocked(uploadToStorage).mockReturnValueOnce(upload.promise);
    const queue = setup();
    queue.add([textFile()]);
    await vi.waitFor(() => expect(uploadToStorage).toHaveBeenCalled());

    const leaving = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(leaving);
    expect(leaving.defaultPrevented).toBe(true);

    upload.resolve();
    await settled(queue);
    const leavingLater = new Event('beforeunload', { cancelable: true });
    window.dispatchEvent(leavingLater);
    expect(leavingLater.defaultPrevented).toBe(false);
  });

  it('collapses submitted rows a while after everything finished, keeping failures', async () => {
    const complete = deferred<DocumentOut>();
    vi.mocked(completeUpload).mockReturnValueOnce(complete.promise);
    const queue = setup();
    queue.add([textFile('ok.txt'), textFile('bad.exe')]);
    await vi.waitFor(() => expect(completeUpload).toHaveBeenCalled());

    // 收起的计时从最后一个传完时开始：此后才换假定时器
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout'] });
    complete.resolve(doc('d1', { status: 'processing' }));
    await vi.advanceTimersByTimeAsync(0);
    expect(first(queue).phase).toBe('submitted');

    await vi.advanceTimersByTimeAsync(QUEUE_COLLAPSE_MS - 1);
    expect(queue.tasks).toHaveLength(2);
    await vi.advanceTimersByTimeAsync(1);
    expect(queue.tasks.map((task) => task.file.name)).toEqual(['bad.exe']);

    queue.remove(first(queue));
    expect(queue.tasks).toHaveLength(0);
  });

  it('starts no new uploads once its component is gone', async () => {
    const uploads = [deferred(), deferred()];
    uploads.forEach((upload) => vi.mocked(uploadToStorage).mockReturnValueOnce(upload.promise));
    const queue = setup();
    queue.add([textFile('a.txt'), textFile('b.txt'), textFile('c.txt')]);
    await vi.waitFor(() => expect(uploadToStorage).toHaveBeenCalledTimes(MAX_PARALLEL_UPLOADS));

    scopes.splice(0).forEach((scope) => scope.stop());
    uploads.forEach((upload) => upload.resolve());
    await vi.waitFor(() => expect(completeUpload).toHaveBeenCalledTimes(MAX_PARALLEL_UPLOADS));
    expect(queue.tasks[2]?.phase).toBe('waiting');
  });
});
