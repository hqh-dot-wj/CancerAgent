import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { listEmbeddingSpaces, listModels, listRoutes, type ProviderOut } from '@/api/modelHub';
import { findByText, flush, mount, probeTableColumns, unmountAll } from '@/testing';
import { credential, drawer, endpoint, provider } from '../shared/fixtures';
import ProviderDrawer from './ProviderDrawer.vue';

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  addCredential: vi.fn(),
  addEndpoint: vi.fn(),
  listModels: vi.fn(),
  listRoutes: vi.fn(),
  listEmbeddingSpaces: vi.fn(),
}));

const MANAGER = { permissions: ['model.read', 'model.manage'] };
const READER = { permissions: ['model.read'] };

const PAST = '2020-01-01T00:00:00Z';
const FUTURE = '2099-01-01T00:00:00Z';

const bailian = provider('prv_1', {
  name: '百炼',
  base_url: 'https://dashscope.example.com/v1',
  chat_protocol: 'openai_compat',
  embed_protocol: 'openai_compat',
  rerank_protocol: 'cohere_rerank',
  dialect: 'qwen',
  auth_type: 'bearer',
  rerank_url: 'https://dashscope.example.com/rerank',
  proxy_url: null,
  rate_limits: { rpm: 600, burst: 20 },
  embed_batch_limit: 10,
  credentials: [
    credential('c1', { label: 'over', status: 'cooldown', cooldown_until: PAST }),
    credential('c2', { label: 'cooling', status: 'cooldown', cooldown_until: FUTURE }),
    credential('c3', { label: 'refilled', status: 'exhausted', cooldown_until: PAST }),
    credential('c4', { label: 'bad', status: 'invalid' }),
  ],
});

function open(target: ProviderOut, viewer = MANAGER): HTMLElement {
  mount(ProviderDrawer, { modelValue: true, provider: target }, viewer);
  return drawer();
}

function configValue(box: HTMLElement, key: string): string {
  return box.querySelector(`.provider-config__${key}`)?.textContent?.trim() ?? '';
}

function credentialRows(box: HTMLElement): string[][] {
  return [...box.querySelectorAll('.credential-table .el-table__body tr')].map((row) =>
    [...row.querySelectorAll('td')].map((cell) => cell.textContent?.trim() ?? ''),
  );
}

describe('ProviderDrawer', () => {
  beforeEach(() => {
    vi.mocked(listModels).mockReset().mockResolvedValue([]);
    vi.mocked(listRoutes).mockReset().mockResolvedValue([]);
    vi.mocked(listEmbeddingSpaces).mockReset().mockResolvedValue([]);
  });

  afterEach(unmountAll);

  it('shows the configuration read-only', async () => {
    const box = open(bailian);
    await flush();

    expect(configValue(box, 'baseUrl')).toBe('https://dashscope.example.com/v1');
    expect(configValue(box, 'authType')).toBe('Bearer 令牌');
    expect(configValue(box, 'dialect')).toBe('通义千问');
    expect(configValue(box, 'protocol')).toBe('OpenAI 兼容');
    expect(configValue(box, 'embedProtocol')).toBe('OpenAI 兼容');
    expect(configValue(box, 'rerankProtocol')).toBe('Cohere Rerank');
    expect(configValue(box, 'embedBatchLimit')).toBe('10');
    expect(configValue(box, 'rerankUrl')).toBe('https://dashscope.example.com/rerank');
    expect(configValue(box, 'proxyUrl')).toBe('—');
    expect(configValue(box, 'rpm')).toBe('600');
    expect(configValue(box, 'burst')).toBe('20');
    expect(box.querySelector('.provider-config input')).toBeNull();
    expect(box.querySelector('.endpoint-table')).toBeNull();
  });

  it('shows a credential whose cooldown has passed as enabled, without the past time', async () => {
    const box = open(bailian);
    await flush();

    const rows = credentialRows(box);
    expect(rows.map((cells) => [cells[0], cells[4]])).toEqual([
      ['over', '正常'],
      ['cooling', '冷却中'],
      ['refilled', '正常'],
      ['bad', '无效'],
    ]);
    expect(rows.map((cells) => cells[5])).toEqual(['—', expect.stringMatching(/2099/), '—', '—']);
    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });

  it('lists nodes only for self-hosted providers', async () => {
    const cluster = provider('prv_2', {
      hosting_type: 'self_hosted',
      endpoints: [endpoint('e1', { name: 'gpu-1' })],
    });
    const box = open(cluster);
    await flush();

    expect(box.querySelector('.endpoint-table')?.textContent).toContain('gpu-1');
    expect(findByText('添加节点', 'button', box)).toBeDefined();
    expect(probeTableColumns().failures).toEqual([]);
  });

  it('offers adding credentials only to managers, and not for keyless auth types', async () => {
    const readerBox = open(bailian, READER);
    await flush();
    expect(findByText('添加凭据', 'button', readerBox)).toBeUndefined();
    unmountAll();

    const managerBox = open(bailian);
    await flush();
    expect(findByText('添加凭据', 'button', managerBox)).toBeDefined();
    unmountAll();

    const headers = open(provider('prv_3', { auth_type: 'custom_headers' }));
    await flush();
    expect(findByText('添加凭据', 'button', headers)).toBeUndefined();
    expect(headers.querySelector('.credential-table')?.textContent).toContain('暂无凭据');
  });
});
