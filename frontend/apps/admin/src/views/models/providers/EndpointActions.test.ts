import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  checkEndpoint,
  deleteEndpoint,
  listEmbeddingSpaces,
  listModels,
  listRoutes,
  setEndpointEnabled,
  updateEndpoint,
} from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, typeInto, unmountAll } from '@/testing';
import {
  confirmBox,
  confirmMessage,
  confirmOk,
  dialog,
  drawer,
  endpoint,
  inputNamed,
  messageTexts,
  provider,
  rowButton,
} from '../shared/fixtures';
import ProviderDrawer from './ProviderDrawer.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
  updateEndpoint: vi.fn(),
  setEndpointEnabled: vi.fn(),
  checkEndpoint: vi.fn(),
  deleteEndpoint: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };
const LATENCY = 42.4;

const fast = endpoint('e1', {
  provider_id: 'prv_2',
  name: 'gpu-1',
  last_latency_ms: LATENCY,
  last_checked_at: '2026-12-21T08:00:00Z',
});
const down = endpoint('e2', {
  name: 'gpu-2',
  status: 'unhealthy',
  last_error: 'connection refused',
});
const off = endpoint('e3', { name: 'gpu-3', status: 'disabled' });
const cluster = provider('prv_2', {
  name: 'GPU 集群',
  hosting_type: 'self_hosted',
  endpoints: [fast, down, off],
});

function open(viewer = MANAGER): HTMLElement {
  mount(ProviderDrawer, { modelValue: true, provider: cluster }, viewer);
  return drawer();
}

function endpointRows(box: HTMLElement): HTMLElement[] {
  return [...box.querySelectorAll<HTMLElement>('.endpoint-table .el-table__body tr')];
}

function cells(row: HTMLElement | undefined): string[] {
  return [...(row?.querySelectorAll('td') ?? [])].map((cell) => cell.textContent?.trim() ?? '');
}

describe('ProviderDrawer node actions', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
    vi.mocked(updateEndpoint).mockReset().mockResolvedValue(fast);
    vi.mocked(setEndpointEnabled).mockReset().mockResolvedValue(fast);
    vi.mocked(checkEndpoint).mockReset();
    vi.mocked(deleteEndpoint).mockReset().mockResolvedValue(undefined);
  });

  afterEach(unmountAll);

  it('shows the latency and check time of the last health check', async () => {
    const box = open();
    await flush();
    const [first, second] = endpointRows(box).map(cells);

    expect(first?.[5]).toBe('42 ms');
    expect(first?.[6]).toMatch(/2026/);
    expect(second?.slice(4, 7)).toEqual(['异常', '—', '—']);
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('renders no node actions without model.manage', async () => {
    const box = open(READER);
    await flush();

    for (const text of ['编辑', '检查', '停用', '删除']) {
      expect(rowButton(endpointRows(box)[0], text), text).toBeUndefined();
    }
  });

  it('reports a passing and a failing check', async () => {
    vi.mocked(checkEndpoint)
      .mockResolvedValueOnce({ ...fast, last_latency_ms: 30.2 })
      .mockResolvedValueOnce({ ...down, last_error: 'timeout' });
    const box = open();
    await flush();

    rowButton(endpointRows(box)[0], '检查')?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('检查通过，耗时 30 ms'));
    rowButton(endpointRows(box)[1], '检查')?.click();
    await vi.waitFor(() => expect(messageTexts()).toContain('timeout'));
    expect(checkEndpoint).toHaveBeenCalledWith({ providerId: 'prv_2', endpointId: 'e2' });
  });

  it('enables a disabled node directly and confirms disabling', async () => {
    const box = open();
    await flush();

    rowButton(endpointRows(box)[2], '启用')?.click();
    await flush();
    expect(setEndpointEnabled).toHaveBeenCalledWith(
      { providerId: 'prv_2', endpointId: 'e3' },
      true,
    );

    rowButton(endpointRows(box)[1], '停用')?.click();
    const confirm = await confirmBox();
    expect(confirmMessage(confirm)).toBe('不再向这个节点分流。');
    confirmOk(confirm)?.click();
    await flush();
    expect(setEndpointEnabled).toHaveBeenCalledWith(
      { providerId: 'prv_2', endpointId: 'e2' },
      false,
    );
  });

  it('edits a node and sends only the changes', async () => {
    const box = open();
    await flush();
    rowButton(endpointRows(box)[0], '编辑')?.click();
    await flush();
    const form = dialog();

    expect(findByText('保存', 'button', form)?.hasAttribute('disabled')).toBe(true);
    typeInto(inputNamed('base_url', form), 'http://10.0.0.9:8000/v1');
    await flush();
    findByText('保存', 'button', form)?.click();
    await flush();

    expect(updateEndpoint).toHaveBeenCalledWith(
      { providerId: 'prv_2', endpointId: 'e1' },
      { base_url: 'http://10.0.0.9:8000/v1' },
    );
    await vi.waitFor(() => expect(messageTexts()).toContain('已保存'));
  });

  it('deletes a node after confirming', async () => {
    const box = open();
    await flush();

    rowButton(endpointRows(box)[0], '删除')?.click();
    const confirm = await confirmBox();
    expect(confirm.querySelector('.el-dialog__title')?.textContent).toBe('删除「gpu-1」');
    confirmOk(confirm)?.click();
    await flush();

    expect(deleteEndpoint).toHaveBeenCalledWith({ providerId: 'prv_2', endpointId: 'e1' });
  });
});
