import { ProblemDetailError } from '@agent-platform/api-client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createRoute, listEmbeddingSpaces, listModels, listRoutes } from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  dialog,
  inputNamed,
  messageTexts,
  model,
  optionTexts,
  pickOption,
  route,
} from '../shared/fixtures';
import RoutesView from '../RoutesView.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  createRoute: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

const paddle = model('o1', { category: 'ocr_doc', display_name: 'Paddle', model_name: 'paddle' });
const mineru = model('o2', { category: 'ocr_doc', display_name: 'MinerU', model_name: 'mineru' });
const unlimited = model('o3', { category: 'ocr_doc', display_name: 'Unl', model_name: 'unl' });
const chat = model('c1', { display_name: 'Qwen', model_name: 'qwen' });

function fallbackNames(box: HTMLElement): string[] {
  return [...box.querySelectorAll('.fallback-list__name')].map((item) => item.textContent ?? '');
}

function fallbackButton(box: HTMLElement, index: number, label: string): HTMLButtonElement {
  const item = box.querySelectorAll('.fallback-list__item')[index];
  return item?.querySelector(`button[aria-label="${label}"]`) as HTMLButtonElement;
}

async function openCreate(): Promise<HTMLElement> {
  findByText('新建路由')?.click();
  await flush();
  return dialog();
}

describe('RoutesView', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([paddle, mineru, unlimited, chat]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(listRoutes)
      .mockReset()
      .mockResolvedValue([
        route('@ocr', {
          category: 'ocr_doc',
          primary_model_id: 'o1',
          fallback_model_ids: ['o2', 'gone'],
        }),
      ]);
    vi.mocked(createRoute).mockReset();
  });

  afterEach(unmountAll);

  it('lists alias, category, primary, ordered fallbacks, residency and status', async () => {
    const { root } = mount(RoutesView, {}, READER);
    await flush();

    expect(root.querySelector('h1')?.textContent).toBe('路由');
    const cells = [...root.querySelectorAll('.el-table__body td')].map((td) =>
      td.textContent?.trim(),
    );
    expect(cells).toEqual(['@ocr', '文档解析', 'Paddle', 'MinerU → gone', '国内', '正常']);
    expect(findByText('新建路由')).toBeUndefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('keeps the alias to lowercase letters, digits and ._/- behind a fixed @', async () => {
    mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    const alias = inputNamed('alias', box);

    expect(box.querySelector('.el-input-group__prepend')?.textContent?.trim()).toBe('@');
    typeInto(alias, 'KB OCR!/v2_1');
    await flush();
    expect(alias.value).toBe('kbocr/v2_1');

    typeInto(alias, '-ocr');
    await vi.waitFor(() => expect(box.textContent).toContain('以小写字母或数字开头'));
    expect(findByText('新建', 'button', box)?.hasAttribute('disabled')).toBe(true);
  });

  it('filters the models by category and orders the fallbacks before creating', async () => {
    vi.mocked(createRoute).mockResolvedValue(route('@kb/ocr'));
    mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    const primary = box.querySelector('.route-form__primary');

    typeInto(inputNamed('alias', box), 'kb/ocr');
    await pickOption(box.querySelector('.route-form__category'), '文档解析');
    expect(optionTexts(primary)).toEqual(['Paddle · paddle', 'MinerU · mineru', 'Unl · unl']);
    await pickOption(primary, 'Paddle · paddle');

    const add = box.querySelector('.fallback-list__add');
    expect(optionTexts(add)).toEqual(['MinerU · mineru', 'Unl · unl']);
    await pickOption(add, 'MinerU · mineru');
    await pickOption(add, 'Unl · unl');
    expect(fallbackNames(box)).toEqual(['MinerU · mineru', 'Unl · unl']);

    fallbackButton(box, 1, '上移').click();
    await flush();
    expect(fallbackNames(box)).toEqual(['Unl · unl', 'MinerU · mineru']);

    findByText('新建', 'button', box)?.click();
    await flush();
    expect(createRoute).toHaveBeenCalledWith({
      alias: '@kb/ocr',
      category: 'ocr_doc',
      primary_model_id: 'o1',
      fallback_model_ids: ['o3', 'o2'],
      max_data_residency: 'domestic',
    });
    await vi.waitFor(() => expect(messageTexts()).toContain('已新建'));
    await vi.waitFor(() => expect(listRoutes).toHaveBeenCalledTimes(2));
  });

  it('reorders fallbacks by dragging and removes them', async () => {
    mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    await pickOption(box.querySelector('.route-form__category'), '文档解析');
    const add = box.querySelector('.fallback-list__add');
    await pickOption(add, 'Paddle · paddle');
    await pickOption(add, 'MinerU · mineru');
    await pickOption(add, 'Unl · unl');

    const items = box.querySelectorAll('.fallback-list__item');
    items[0]?.dispatchEvent(new Event('dragstart', { bubbles: true }));
    items[2]?.dispatchEvent(new Event('drop', { bubbles: true, cancelable: true }));
    await flush();
    expect(fallbackNames(box)).toEqual(['MinerU · mineru', 'Unl · unl', 'Paddle · paddle']);

    fallbackButton(box, 0, '移除').click();
    await flush();
    expect(fallbackNames(box)).toEqual(['Unl · unl', 'Paddle · paddle']);

    await pickOption(box.querySelector('.route-form__primary'), 'Paddle · paddle');
    expect(fallbackNames(box)).toEqual(['Unl · unl']);
    await pickOption(box.querySelector('.route-form__category'), '对话');
    expect(fallbackNames(box)).toEqual([]);
  });

  it('shows a taken alias under the alias field', async () => {
    vi.mocked(createRoute).mockRejectedValue(
      new ProblemDetailError({
        type: 'about:blank',
        title: 'taken',
        status: 409,
        code: 'MODEL_ROUTE_ALIAS_CONFLICT',
      }),
    );
    mount(RoutesView, {}, MANAGER);
    await flush();
    const box = await openCreate();
    typeInto(inputNamed('alias', box), 'ocr');
    await pickOption(box.querySelector('.route-form__category'), '对话');
    await pickOption(box.querySelector('.route-form__primary'), 'Qwen · qwen');
    findByText('新建', 'button', box)?.click();

    await vi.waitFor(() =>
      expect(inputNamed('alias', box).closest('.el-form-item')?.textContent).toContain(
        '别名已被使用',
      ),
    );
    typeInto(inputNamed('alias', box), 'ocr2');
    await flush();
    expect(box.textContent).not.toContain('别名已被使用');
  });
});
