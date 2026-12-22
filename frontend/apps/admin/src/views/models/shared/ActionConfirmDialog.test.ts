import { afterEach, describe, expect, it, vi } from 'vitest';
import type { ReferencesOut } from '@/api/modelHub';
import { findByText, flush, mount, unmountAll } from '@/testing';
import ActionConfirmDialog from './ActionConfirmDialog.vue';
import type { ConfirmRequest } from './confirmRequest';
import {
  confirmBox,
  confirmMessage,
  confirmOk,
  confirmReferences,
  messageTexts,
  problem,
  reference,
} from './fixtures';

const CONFLICT = 409;

function request(extra: Partial<ConfirmRequest> = {}): ConfirmRequest {
  return {
    title: '删除「m1」',
    confirmText: '删除',
    danger: true,
    message: (items) => (items.length > 0 ? `${items.length} 处在用` : '删除后不能恢复。'),
    run: vi.fn().mockResolvedValue(undefined),
    ...extra,
  };
}

function open(target: ConfirmRequest): { modelValue: ConfirmRequest | undefined } {
  const mounted = mount(ActionConfirmDialog, {
    modelValue: target as ConfirmRequest | undefined,
    'onUpdate:modelValue': (next: ConfirmRequest | undefined) => {
      mounted.props.modelValue = next;
    },
  });
  return mounted.props;
}

describe('ActionConfirmDialog', () => {
  afterEach(unmountAll);

  it('lists the references and offers no confirm button when deleting is blocked', async () => {
    const references = vi.fn<() => Promise<ReferencesOut>>().mockResolvedValue({
      items: [
        reference('knowledge_base', 'kb1', { label: '产品手册', field: 'ocr_model_or_route' }),
        reference('route', 'r1', { label: '@ocr', field: 'primary_model_id' }),
      ],
    });
    const target = request({ references, blockWhenReferenced: true });
    open(target);

    const box = await confirmBox();
    expect(confirmMessage(box)).toBe('2 处在用');
    expect(confirmReferences(box)).toEqual(['知识库 产品手册 OCR', '路由 @ocr 主模型']);
    expect(confirmOk(box)).toBeNull();
    expect(findByText('关闭', 'button', box)).toBeDefined();
    expect(target.run).not.toHaveBeenCalled();
  });

  it('runs the action and closes when nothing references it', async () => {
    const references = vi.fn<() => Promise<ReferencesOut>>().mockResolvedValue({ items: [] });
    const target = request({ references, blockWhenReferenced: true });
    const props = open(target);

    const box = await confirmBox();
    expect(confirmMessage(box)).toBe('删除后不能恢复。');
    expect(confirmReferences(box)).toEqual([]);
    confirmOk(box)?.click();
    await flush();

    expect(target.run).toHaveBeenCalledTimes(1);
    await vi.waitFor(() => expect(props.modelValue).toBeUndefined());
  });

  it('still allows disabling a referenced resource and lists what uses it', async () => {
    const references = vi
      .fn<() => Promise<ReferencesOut>>()
      .mockResolvedValue({ items: [reference('knowledge_base', 'kb1')] });
    const target = request({ references, title: '停用「m1」', confirmText: '停用' });
    open(target);

    const box = await confirmBox();
    expect(confirmMessage(box)).toBe('1 处在用');
    expect(confirmReferences(box)).toHaveLength(1);
    expect(confirmOk(box)?.textContent?.trim()).toBe('停用');
  });

  it('reloads the references when the delete is refused as in use', async () => {
    const references = vi
      .fn<() => Promise<ReferencesOut>>()
      .mockResolvedValueOnce({ items: [] })
      .mockResolvedValue({
        items: [reference('route', 'r9', { label: '@late', field: 'fallback_model_ids' })],
      });
    const run = vi.fn().mockRejectedValue(problem('MODEL_HUB_RESOURCE_IN_USE', CONFLICT));
    open(request({ references, run, blockWhenReferenced: true }));

    const box = await confirmBox();
    confirmOk(box)?.click();

    await vi.waitFor(() => expect(confirmReferences(box)).toEqual(['路由 @late 备用模型']));
    expect(references).toHaveBeenCalledTimes(2);
    expect(confirmOk(box)).toBeNull();
  });

  it('shows the error text and keeps the box open when the action fails', async () => {
    const run = vi.fn().mockRejectedValue(problem('ROUTE_NOT_FOUND', 404));
    const props = open(request({ run }));

    const box = await confirmBox();
    confirmOk(box)?.click();

    await vi.waitFor(() => expect(messageTexts()).toContain('路由不存在'));
    expect(props.modelValue).toBeDefined();
  });

  it('offers a retry instead of the confirm button when the references fail to load', async () => {
    const references = vi
      .fn<() => Promise<ReferencesOut>>()
      .mockRejectedValueOnce(problem('MODEL_HUB_UNINITIALIZED', 503))
      .mockResolvedValue({ items: [] });
    open(request({ references, blockWhenReferenced: true }));

    const box = await confirmBox();
    expect(box.textContent).toContain('加载失败');
    expect(confirmOk(box)?.hasAttribute('disabled')).toBe(true);
    findByText('重试', 'button', box)?.click();

    await vi.waitFor(() => expect(confirmMessage(box)).toBe('删除后不能恢复。'));
    expect(confirmOk(box)?.hasAttribute('disabled')).toBe(false);
  });
});
