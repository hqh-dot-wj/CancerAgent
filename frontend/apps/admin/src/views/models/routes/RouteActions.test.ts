import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fetchGrants, type GrantListOut } from '@/api/grants';
import {
  deleteRoute,
  listEmbeddingSpaces,
  listModels,
  listRouteReferences,
  listRoutes,
  setRouteEnabled,
  testRoute,
  updateRoute,
} from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  confirmBox,
  confirmMessage,
  confirmOk,
  confirmReferences,
  dialog,
  drawer,
  inputNamed,
  messageTexts,
  model,
  optionTexts,
  pickOption,
  problem,
  reference,
  route,
  rowButton,
} from '../shared/fixtures';
import RoutesView from '../RoutesView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  updateRoute: vi.fn(),
  setRouteEnabled: vi.fn(),
  deleteRoute: vi.fn(),
  listRouteReferences: vi.fn(),
  testRoute: vi.fn(),
}));

vi.mock('@/api/grants', async (original) => ({
  ...(await original<typeof import('@/api/grants')>()),
  fetchGrants: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };
const LATENCY = 512.4;
const BAD_REQUEST = 400;

const paddle = model('o1', { category: 'ocr_doc', display_name: 'Paddle', model_name: 'paddle' });
const mineru = model('o2', { category: 'ocr_doc', display_name: 'MinerU', model_name: 'mineru' });
const retired = model('o3', {
  category: 'ocr_doc',
  display_name: 'Old',
  model_name: 'old',
  status: 'disabled',
});
const ocrRoute = route('@ocr', {
  category: 'ocr_doc',
  primary_model_id: 'o1',
  economy_model_id: 'o2',
  fallback_model_ids: ['o3'],
  description: '知识库解析',
});
const off = route('@off', { status: 'disabled', primary_model_id: 'o1', category: 'ocr_doc' });

/** 新建路由时的默认授权：全员「使用」 */
const GRANTS: GrantListOut = {
  resource: { resource_type: 'model', resource_id: 'mrt_@ocr', name: '@ocr' },
  owner: null,
  my_actions: ['use', 'grant'],
  grantable_levels: [2],
  can_grant_everyone: true,
  items: [
    {
      subject: { subject_type: 'everyone', subject_id: '*', name: '全员', detail: null },
      level: 2,
      granted_by: null,
      granted_at: '2026-12-01T08:00:00Z',
      editable: true,
      removable: true,
    },
  ],
};

function rows(root: HTMLElement): HTMLElement[] {
  return [...root.querySelectorAll<HTMLElement>('.el-table__body tr')];
}

async function openEdit(root: HTMLElement): Promise<HTMLElement> {
  rowButton(rows(root)[0], '编辑')?.click();
  await flush();
  return dialog();
}

describe('RoutesView row actions', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([paddle, mineru, retired]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([ocrRoute, off]);
    vi.mocked(updateRoute).mockReset().mockResolvedValue(ocrRoute);
    vi.mocked(setRouteEnabled).mockReset().mockResolvedValue(ocrRoute);
    vi.mocked(deleteRoute).mockReset().mockResolvedValue(undefined);
    vi.mocked(listRouteReferences).mockReset().mockResolvedValue({ items: [] });
    vi.mocked(testRoute).mockReset();
    vi.mocked(fetchGrants).mockReset().mockResolvedValue(GRANTS);
  });

  afterEach(unmountAll);

  it('shows the description and renders actions only with model.manage', async () => {
    const reader = mount(RoutesView, {}, READER);
    await flush();
    expect(rows(reader.root)[0]?.textContent).toContain('知识库解析');
    expect(rowButton(rows(reader.root)[0], '测试')).toBeUndefined();
    expect(rowButton(rows(reader.root)[0], '编辑')).toBeUndefined();
    unmountAll();

    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();
    const [first, second] = rows(root);
    expect(rowButton(first, '停用')).toBeDefined();
    expect(rowButton(second, '启用')).toBeDefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('tells which model actually served the test and how long it took', async () => {
    vi.mocked(testRoute).mockResolvedValue({
      ok: true,
      model_id: 'o1',
      served_model_id: 'o2',
      transition: 'fallback',
      category: 'ocr_doc',
      latency_ms: LATENCY,
      detail: 'ok',
    });
    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '测试')?.click();

    await vi.waitFor(() => expect(messageTexts()).toContain('实际使用 MinerU，耗时 512 ms'));
    expect(testRoute).toHaveBeenCalledWith('mrt_@ocr');
  });

  it('edits with alias and category read-only, keeps disabled fallbacks named, sends only changes', async () => {
    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openEdit(root);

    expect(inputNamed('alias', box).value).toBe('@ocr');
    expect(inputNamed('alias', box).disabled).toBe(true);
    expect(box.querySelector('.route-form__category .is-disabled')).not.toBeNull();
    expect(box.querySelector('.fallback-list__name')?.textContent).toBe('Old · old');
    expect(findByText('保存', 'button', box)?.hasAttribute('disabled')).toBe(true);

    typeInto(inputNamed('description', box), '');
    await flush();
    findByText('保存', 'button', box)?.click();
    await flush();

    expect(updateRoute).toHaveBeenCalledWith('mrt_@ocr', { description: null });
    await vi.waitFor(() => expect(messageTexts()).toContain('已保存'));
  });

  it('says which knowledge bases switch over when the primary model changes', async () => {
    vi.mocked(listRouteReferences).mockResolvedValue({
      items: [reference('knowledge_base', 'kb1', { field: 'ocr_model_or_route' })],
    });
    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openEdit(root);
    await flush();
    expect(box.querySelector('.route-fields__hint')).toBeNull();

    const primary = box.querySelector('.route-form__primary');
    expect(optionTexts(primary)).toEqual(['Paddle · paddle', 'MinerU · mineru', 'Old · old']);
    await pickOption(primary, 'MinerU · mineru');

    expect(box.querySelector('.route-fields__hint')?.textContent).toBe('1 个知识库会改用新模型。');
    findByText('保存', 'button', box)?.click();
    await flush();
    expect(updateRoute).toHaveBeenCalledWith('mrt_@ocr', {
      primary_model_id: 'o2',
      economy_model_id: null,
    });
  });

  it('explains a disabled primary model', async () => {
    vi.mocked(updateRoute).mockRejectedValue(problem('ROUTE_TARGET_MODEL_DISABLED', BAD_REQUEST));
    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openEdit(root);
    await pickOption(box.querySelector('.route-form__primary'), 'Old · old');
    findByText('保存', 'button', box)?.click();

    await vi.waitFor(() => expect(messageTexts()).toContain('主模型已停用'));
  });

  it('lists the knowledge bases that fail before disabling', async () => {
    vi.mocked(listRouteReferences).mockResolvedValue({
      items: [
        reference('knowledge_base', 'kb1', { label: '产品手册', field: 'ocr_model_or_route' }),
        reference('config', 'KNOWLEDGE_OCR_DEFAULT_ROUTE', {
          label: '默认 OCR',
          field: 'KNOWLEDGE_OCR_DEFAULT_ROUTE',
        }),
      ],
    });
    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[0], '停用')?.click();
    const box = await confirmBox();
    expect(confirmMessage(box)).toBe('1 个知识库、1 项配置在用，停用后它们的调用会失败。');
    expect(confirmReferences(box)).toEqual(['知识库 产品手册 OCR', '配置 默认 OCR 默认 OCR 路由']);
    confirmOk(box)?.click();
    await flush();
    expect(setRouteEnabled).toHaveBeenCalledWith('mrt_@ocr', false);
  });

  it('enables directly, refuses to delete when referenced and deletes otherwise', async () => {
    vi.mocked(listRouteReferences)
      .mockResolvedValueOnce({ items: [reference('knowledge_base', 'kb1')] })
      .mockResolvedValue({ items: [] });
    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();

    rowButton(rows(root)[1], '启用')?.click();
    await flush();
    expect(setRouteEnabled).toHaveBeenCalledWith('mrt_@off', true);

    rowButton(rows(root)[0], '删除')?.click();
    let box = await confirmBox();
    expect(confirmMessage(box)).toBe('1 个知识库在用，不能删除。');
    expect(confirmOk(box)).toBeNull();
    box.querySelector<HTMLButtonElement>('.el-dialog__footer button')?.click();
    await flush();

    rowButton(rows(root)[1], '删除')?.click();
    box = await confirmBox();
    confirmOk(box)?.click();
    await flush();
    expect(deleteRoute).toHaveBeenCalledWith('mrt_@off');
  });

  it('opens the grants of the clicked route by its id, only with model.manage', async () => {
    const reader = mount(RoutesView, {}, READER);
    await flush();
    expect(rowButton(rows(reader.root)[0], '授权')).toBeUndefined();
    unmountAll();

    const { root } = mount(RoutesView, {}, MANAGER);
    await flush();
    rowButton(rows(root)[0], '授权')?.click();

    await vi.waitFor(() => expect(drawer()?.textContent).toContain('全员'));
    expect(drawer().querySelector('h2')?.textContent).toBe('@ocr');
    expect(fetchGrants).toHaveBeenCalledWith(
      { resourceType: 'model', resourceId: 'mrt_@ocr' },
      expect.any(AbortSignal),
    );

    drawer().querySelector<HTMLButtonElement>('.el-drawer__close-btn')?.click();
    await flush();
    rowButton(rows(root)[1], '授权')?.click();
    await vi.waitFor(() =>
      expect(fetchGrants).toHaveBeenLastCalledWith(
        { resourceType: 'model', resourceId: 'mrt_@off' },
        expect.any(AbortSignal),
      ),
    );
    expect(drawer().querySelector('h2')?.textContent).toBe('@off');
  });
});
