import { flushPromises } from '@vue/test-utils';
import { describe, expect, it } from 'vitest';
import {
  makeBrief,
  makeVersion,
  openPage,
  OWNER,
  PACKAGE_REF,
  pageOf,
  pageText,
  Problem,
  stubApi,
  waitFor,
} from '@/testing';
import { PACKAGE_MAX_BYTES } from '@/utils/limits';

const UPLOAD = 'POST /packages/uploads';
const VERSION = '/packages/com.example/douyin-publisher/versions/1.2.0';

/** 在文件选择框里选一个文件 */
function pick(file: File): void {
  const input = document.querySelector<HTMLInputElement>('input[type="file"]');
  if (!input) {
    throw new Error('没有文件选择框');
  }
  Object.defineProperty(input, 'files', { value: [file], configurable: true });
  input.dispatchEvent(new Event('change'));
}

function makeFile(name = 'tool.agentpkg'): File {
  return new File(['test-package-bytes'], name);
}

/** 把几个文件一起拖进来 */
function drop(files: File[]): void {
  const event = new Event('drop', { bubbles: true, cancelable: true });
  Object.defineProperty(event, 'dataTransfer', { value: { files, items: [] } });
  document.querySelector('.el-upload-dragger')?.dispatchEvent(event);
}

const messages = (kind: 'success' | 'error') =>
  [...document.querySelectorAll(`.el-message--${kind}`)].map((item) => item.textContent?.trim());

describe('UploadView', () => {
  it('传成功后直接去这个版本的详情页', async () => {
    const version = makeBrief({ status: 'checking' });
    const api = stubApi({
      [UPLOAD]: { package: PACKAGE_REF, version },
      [`GET ${VERSION}`]: makeVersion({ status: 'checking', manifest: null, permissions: null }),
    });
    const { router } = await openPage('/upload', OWNER);
    const file = makeFile();
    pick(file);
    await waitFor(() => expect(router.currentRoute.value.path).toBe(VERSION));
    const { body } = api.sent(UPLOAD)[0] ?? {};
    expect(body).toBeInstanceOf(FormData);
    expect((body as FormData).get('file')).toMatchObject({ name: file.name, size: file.size });
    await waitFor(() => expect(pageText()).toContain('检查中'));
  });

  it('包不合规：逐条列出位置、说明和错误码，整个包的问题也写明', async () => {
    const issues = [
      { code: 'MANIFEST_INVALID', path: 'manifest.json#/operations/0/entry', message: '没有入口' },
      { code: 'PACKAGE_FILE_TYPE_NOT_ALLOWED', path: 'src/helper.so', message: '文件类型不行' },
      { code: 'PACKAGE_TOO_LARGE', path: '', message: '解开后太大' },
    ];
    stubApi({ [UPLOAD]: new Problem(422, 'PACKAGE_INVALID', { issues }) });
    const { router } = await openPage('/upload', OWNER);
    pick(makeFile());
    await waitFor(() => expect(document.querySelectorAll('tbody tr')).toHaveLength(3));
    const rows = [...document.querySelectorAll('tbody tr')].map((row) => row.textContent);
    issues.forEach((issue, index) => {
      expect(rows[index]).toContain(issue.path || '整个包');
      expect(rows[index]).toContain(issue.message);
      expect(rows[index]).toContain(issue.code);
    });
    expect(document.querySelector('.el-alert')?.textContent).toContain('包不合规');
    expect(router.currentRoute.value.path).toBe('/upload');
  });

  it('重新选一个文件时，上一次的错误清掉', async () => {
    const issues = [{ code: 'PACKAGE_INVALID', path: 'a.txt', message: '第一次的问题' }];
    const api = stubApi({ [UPLOAD]: new Problem(422, 'PACKAGE_INVALID', { issues }) });
    await openPage('/upload', OWNER);
    pick(makeFile());
    await waitFor(() => expect(pageText()).toContain('第一次的问题'));
    api.on(UPLOAD, new Problem(409, 'VERSION_EXISTS'));
    pick(makeFile());
    await waitFor(() => expect(pageText()).toContain('这个版本号已经上传过了'));
    expect(pageText()).not.toContain('第一次的问题');
  });

  it('超过上限的不发出去，直接说明', async () => {
    const api = stubApi();
    await openPage('/upload', OWNER);
    const file = makeFile();
    Object.defineProperty(file, 'size', { value: PACKAGE_MAX_BYTES + 1 });
    pick(file);
    await waitFor(() => expect(pageText()).toContain('包太大了'));
    await flushPromises();
    expect(api.calls).toEqual([]);
  });

  it('错误说明里的标记只当文字，不生成元素', async () => {
    const issues = [{ code: 'PACKAGE_PATH_INVALID', path: '<b>x</b>', message: '<i>y</i>\u202E' }];
    stubApi({ [UPLOAD]: new Problem(422, 'PACKAGE_INVALID', { issues }) });
    await openPage('/upload', OWNER);
    pick(makeFile());
    await waitFor(() => expect(pageText()).toContain('<b>x</b>'));
    expect(pageText()).toContain('<i>y</i>[U+202E]');
    expect(document.querySelector('tbody b, tbody i')).toBeNull();
  });
});

describe('还没传完就去了别的页面', () => {
  const DONE = { package: PACKAGE_REF, version: makeBrief({ status: 'checking' }) };

  /** 选好文件，上传发出去了但还没回来；finish 决定什么时候回来、回来什么 */
  async function startUpload() {
    let finish: (reply: unknown) => void = () => undefined;
    const api = stubApi({
      [UPLOAD]: () => new Promise((resolve) => (finish = resolve)),
      'GET /packages': pageOf([]),
    });
    const { router } = await openPage('/upload', OWNER);
    pick(makeFile());
    await waitFor(() => expect(api.sent(UPLOAD)).toHaveLength(1));
    return { router, finish: (reply: unknown) => finish(reply) };
  }

  it('传成功了只弹提示，写明是哪个版本，不再跳走', async () => {
    const { router, finish } = await startUpload();
    await router.push('/packages');
    finish(DONE);
    await waitFor(() => expect(messages('success')).toEqual(['抖音作品发布 1.2.0 已上传']));
    await flushPromises();
    expect(router.currentRoute.value.path).toBe('/packages');
  });

  it('点了别的页面、还没切过去的时候传成功，也照要去的走', async () => {
    const { router, finish } = await startUpload();
    const leaving = router.push('/packages');
    finish(DONE);
    await leaving;
    await waitFor(() => expect(messages('success')).toHaveLength(1));
    await flushPromises();
    expect(router.currentRoute.value.path).toBe('/packages');
  });

  it('没传成也弹提示，写明是哪个文件、为什么', async () => {
    const { router, finish } = await startUpload();
    await router.push('/packages');
    finish(new Problem(422, 'PACKAGE_INVALID'));
    await waitFor(() => expect(messages('error')).toEqual(['tool.agentpkg 上传失败：包不合规']));
    expect(router.currentRoute.value.path).toBe('/packages');
  });
});

describe('一次拖进来几个', () => {
  it('一个都不传，说明一次只能上传一个；再拖一个照常传', async () => {
    const api = stubApi({ [UPLOAD]: new Problem(409, 'VERSION_EXISTS') });
    await openPage('/upload', OWNER);
    drop([makeFile('a.agentpkg'), makeFile('b.agentpkg')]);
    await waitFor(() => expect(pageText()).toContain('一次只能上传一个'));
    await flushPromises();
    expect(api.calls).toEqual([]);

    drop([makeFile('a.agentpkg')]);
    await waitFor(() => expect(pageText()).toContain('这个版本号已经上传过了'));
    expect(pageText()).not.toContain('一次只能上传一个');
    expect(api.sent(UPLOAD)).toHaveLength(1);
  });

  it('一个接一个地传不受影响', async () => {
    const api = stubApi({ [UPLOAD]: new Problem(409, 'VERSION_EXISTS') });
    await openPage('/upload', OWNER);
    for (const count of [1, 2, 3]) {
      drop([makeFile()]);
      await waitFor(() => expect(api.sent(UPLOAD)).toHaveLength(count));
      await waitFor(() => expect(document.querySelector('.el-upload.is-disabled')).toBeNull());
    }
    expect(pageText()).not.toContain('一次只能上传一个');
  });
});
