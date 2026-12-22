import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  createEmbeddingSpace,
  listEmbeddingSpaces,
  listModels,
  listRoutes,
  listSpaceReferences,
} from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  acceptConfirm,
  dialog,
  inputNamed,
  messageTexts,
  model,
  optionTexts,
  pickOption,
  reference,
  referenceRows,
  rowButton,
  space,
} from '../shared/fixtures';
import SpacesView from '../SpacesView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  createEmbeddingSpace: vi.fn(),
  listSpaceReferences: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

const embed = model('emb', {
  category: 'embedding',
  display_name: '百炼向量 v4',
  model_name: 'text-embedding-v4',
});
const chat = model('chat', { display_name: '通义千问' });

async function fillForm(): Promise<HTMLElement> {
  findByText('新建向量空间')?.click();
  await flush();
  const box = dialog();
  typeInto(inputNamed('name', box), '通用 1024');
  await pickOption(box.querySelector('.space-form__model'), '百炼向量 v4 · text-embedding-v4');
  return box;
}

describe('SpacesView', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([embed, chat]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces)
      .mockReset()
      .mockResolvedValue([space(3, { name: '通用', model_id: 'emb', vector_type: 'halfvec' })]);
    vi.mocked(createEmbeddingSpace).mockReset();
    vi.mocked(listSpaceReferences).mockReset().mockResolvedValue({ items: [] });
  });

  afterEach(unmountAll);

  it('lists id, name, model, dimensions, type and model version', async () => {
    const { root } = mount(SpacesView, {}, READER);
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('向量空间');
    const cells = [...root.querySelectorAll('.el-table__body td')].map((td) =>
      td.textContent?.trim(),
    );
    expect(cells).toEqual(['3', '通用', '百炼向量 v4', '1024', 'halfvec', 'v1']);
    expect(findByText('新建向量空间')).toBeUndefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('offers a retry when the first load fails', async () => {
    vi.mocked(listEmbeddingSpaces).mockRejectedValueOnce(new TypeError('offline'));
    const { root } = mount(SpacesView, {}, READER);
    await flush();

    expect(root.textContent).toContain('加载失败');
    findByText('重试', 'button', root)?.click();
    await vi.waitFor(() => expect(root.textContent).toContain('通用'));
    expect(root.textContent).toContain('共 1 条');
  });

  it('shows the empty state with a create button for managers', async () => {
    vi.mocked(listEmbeddingSpaces).mockResolvedValue([]);
    const { root } = mount(SpacesView, {}, MANAGER);
    await flush();

    expect(root.textContent).toContain('暂无向量空间');
    expect(root.querySelectorAll('.empty-state button')).toHaveLength(1);
  });

  it('confirms that the space cannot change, then creates it with detected dimensions', async () => {
    vi.mocked(createEmbeddingSpace).mockResolvedValue(space(4));
    mount(SpacesView, {}, MANAGER);
    await flush();
    const box = await fillForm();

    expect(optionTexts(box.querySelector('.space-form__model'))).toEqual([
      '百炼向量 v4 · text-embedding-v4',
    ]);
    expect(inputNamed('dims', box).placeholder).toBe('自动探测');
    findByText('创建', 'button', box)?.click();

    expect(await acceptConfirm()).toBe('创建后不能修改；换模型要新建空间再迁移。');
    await vi.waitFor(() =>
      expect(createEmbeddingSpace).toHaveBeenCalledWith({
        name: '通用 1024',
        model_id: 'emb',
        vector_type: 'vector',
        model_version: 'v1',
        input_format: 'passage_query',
      }),
    );
    await vi.waitFor(() => expect(messageTexts()).toContain('已新建'));
    await vi.waitFor(() => expect(listEmbeddingSpaces).toHaveBeenCalledTimes(2));
  });

  it('keeps the dialog open and shows the error when creating fails', async () => {
    vi.mocked(createEmbeddingSpace).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'bad',
        status: 400,
        code: 'INVALID_EMBEDDING_MODEL_CATEGORY',
      }),
    );
    mount(SpacesView, {}, MANAGER);
    await flush();
    const box = await fillForm();
    findByText('创建', 'button', box)?.click();
    await acceptConfirm();

    await vi.waitFor(() => expect(messageTexts()).toContain('向量空间只能用向量模型'));
    expect(dialog().querySelector('input[name="name"]')).not.toBeNull();
  });

  it('lists who uses a space, for managers only', async () => {
    vi.mocked(listSpaceReferences).mockResolvedValue({
      items: [
        reference('knowledge_base', 'kb1', { label: '产品手册', field: 'space_id' }),
        reference('space_migration', 'mig1', { label: '产品手册', field: 'pending_space_id' }),
      ],
    });
    const reader = mount(SpacesView, {}, READER);
    await flush();
    expect(rowButton(reader.root.querySelector('.el-table__body tr') ?? undefined, '引用')).toBe(
      undefined,
    );
    unmountAll();

    const { root } = mount(SpacesView, {}, MANAGER);
    await flush();
    rowButton(root.querySelector('.el-table__body tr') ?? undefined, '引用')?.click();
    await flush();

    const box = dialog();
    expect(box.querySelector('.el-dialog__title')?.textContent).toBe('「通用」的引用');
    await vi.waitFor(() =>
      expect(referenceRows(box)).toEqual([
        '知识库 产品手册 向量空间',
        '换模型 产品手册 迁移中的新空间',
      ]),
    );
    expect(listSpaceReferences).toHaveBeenCalledWith(3, expect.any(AbortSignal));
  });

  it('says so when nothing uses the space', async () => {
    const { root } = mount(SpacesView, {}, MANAGER);
    await flush();
    rowButton(root.querySelector('.el-table__body tr') ?? undefined, '引用')?.click();

    await vi.waitFor(() => expect(dialog().textContent).toContain('暂无引用'));
  });
});
