import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { findByText, flush, mount, unmountAll } from '@/testing';
import type { UploadFailure } from './uploadFailure';
import UploadQueue from './UploadQueue.vue';
import type { UploadPhase, UploadTask } from './useUploadQueue';

const EXISTING = '0193f5d2-7c1e-7a00-8000-000000000001';

let key = 0;

function task(phase: UploadPhase, patch: Partial<UploadTask> = {}): UploadTask {
  key += 1;
  return {
    key,
    file: new File(['x'], `file-${key}.txt`),
    phase,
    progress: 0,
    stored: false,
    ...patch,
  };
}

const duplicate: UploadFailure = {
  kind: 'problem',
  error: new ProblemDetailError({
    type: 'about:blank',
    title: 'Conflict',
    status: 409,
    code: 'DOCUMENT_DUPLICATE',
    detail: `已有文档 ${EXISTING}`,
  }),
};

function items(): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.upload-queue__item')];
}

function statuses(): string[] {
  return items().map((item) => item.querySelector('.upload-queue__status')?.textContent ?? '');
}

function buttonsOf(item: HTMLElement | undefined): string[] {
  return [...(item?.querySelectorAll('button') ?? [])].map(
    (button) => button.textContent?.trim() || (button.getAttribute('aria-label') ?? ''),
  );
}

describe('UploadQueue', () => {
  afterEach(unmountAll);

  it('describes each phase and offers retry, view and remove where they help', async () => {
    const onView = vi.fn();
    const onRetry = vi.fn();
    const tasks = [
      task('waiting'),
      task('hashing'),
      task('uploading', { progress: 0.424 }),
      task('submitted', { progress: 1 }),
      task('failed', { failure: { kind: 'storage', status: 403 } }),
      task('failed', { failure: duplicate }),
      task('failed', { failure: { kind: 'message', key: 'errors.UNSUPPORTED_FILE_TYPE' } }),
    ];
    mount(UploadQueue, { tasks, onView, onRetry });
    await flush();

    expect(statuses()).toEqual([
      '等待中',
      '计算指纹',
      '上传中 42%',
      '已提交',
      '存储拒绝了上传（403）',
      '已存在',
      '不支持的文件类型',
    ]);
    expect(items().map(buttonsOf)).toEqual([
      [],
      [],
      [],
      [],
      ['重试', '移除'],
      ['查看', '移除'],
      ['移除'],
    ]);

    findByText('查看', 'button', items()[5])?.click();
    findByText('重试', 'button', items()[4])?.click();
    expect(onView).toHaveBeenCalledWith(EXISTING);
    expect(onRetry).toHaveBeenCalledWith(tasks[4]);
  });
});
