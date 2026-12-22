import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import {
  AGENT_ID,
  agentTools,
  httpCredential,
  lastDialog,
  withTools,
} from '@/views/agents/bindings/bindingsTesting';
import {
  allDisabled,
  chainGraph,
  changeNumber,
  choose,
  fieldError,
  fieldOf,
  inputOf,
  lastCall,
  mountNode,
  stubLayout,
  typeTemplate,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, Issue, NodeConfigOf, NodeOf } from '@/workflow/dsl/types';
import { httpRequestSpec } from '.';
import HttpRequestCard from './HttpRequestCard.vue';
import HttpRequestPanel from './HttpRequestPanel.vue';
import {
  HTTP_PAIR_NAME_MAX_LENGTH,
  HTTP_PAIRS_MAX,
  HTTP_TIMEOUT_DEFAULT_MS,
  HTTP_TIMEOUT_MAX_MS,
  HTTP_TIMEOUT_MIN_MS,
} from './httpRequest';

const checkHttpTarget = vi.fn();
const listHttpCredentials = vi.fn();
const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/toolBindings', async (original) => ({
  ...(await original<typeof import('@/api/toolBindings')>()),
  checkHttpTarget: (...args: unknown[]) => checkHttpTarget(...args),
  listHttpCredentials: (...args: unknown[]) => listHttpCredentials(...args),
  listToolBindings: vi.fn().mockResolvedValue([]),
}));

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

type HttpConfig = NodeConfigOf<'http_request'>;

interface SchemaProps {
  properties: Record<string, { maxItems?: number; maxLength?: number; maximum?: number }>;
}
const schemas = (
  JSON.parse(openapiText) as { components: { schemas: Record<string, SchemaProps> } }
).components.schemas;

const NODE_ID = 'http_1';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };
const URL = 'https://api.example.com/orders/{{#start.id#}}';
const TIMEOUT_MS = 5000;
const API_KEY = httpCredential('c1', { name: '订单接口' });

function httpNode(config: Partial<HttpConfig> = {}): NodeOf<'http_request'> {
  const base = httpRequestSpec.defaultConfig({ kind: 'task' });
  return { id: NODE_ID, type: 'http_request', title: '', config: { ...base, ...config } };
}

function op(path: (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

function setupPanel(node: NodeOf<'http_request'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, node]);
  const panel = withTools(HttpRequestPanel, agentTools());
  const mounted = mountNode(panel, { graph, node, disabled: false, onApply, ...extra });
  return { ...mounted, onApply };
}

/** 地址框失焦（焦点去了框外） */
function leaveUrl(): void {
  const editor = fieldOf(NODE_ID, '/config/url')?.querySelector('.cm-content');
  editor?.dispatchEvent(new FocusEvent('focusout', { bubbles: true, relatedTarget: null }));
}

function chooseBody(label: string): void {
  const item = [...document.querySelectorAll('.el-radio-button')].find(
    (element) => element.textContent?.trim() === label,
  );
  item?.querySelector('input')?.click();
}

describe('http request node', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
    listHttpCredentials.mockResolvedValue([API_KEY]);
    checkHttpTarget.mockResolvedValue({ allowed: true, code: null });
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('bounds match the DSL schema', () => {
    const config = schemas.HttpRequestConfig?.properties ?? {};
    const pair = schemas.HttpPair?.properties ?? {};
    expect(config.query?.maxItems).toBe(HTTP_PAIRS_MAX);
    expect(config.headers?.maxItems).toBe(HTTP_PAIRS_MAX);
    expect(config.timeout_ms?.maximum).toBe(HTTP_TIMEOUT_MAX_MS);
    expect(pair.name?.maxLength).toBe(HTTP_PAIR_NAME_MAX_LENGTH);
  });

  it('card shows the method and the fixed host', async () => {
    const node = httpNode({
      method: 'POST',
      url: 'https://api.example.com:8443/v1/{{#start.id#}}',
    });
    const { root } = mountNode(HttpRequestCard, { node, kind: 'task' });
    await flush();
    const parts = [...root.querySelectorAll('.http-request-card span')].map(
      (span) => span.textContent,
    );
    expect(parts).toEqual(['POST', 'api.example.com:8443']);
  });

  it('panel edits the method, the url and the timeout', async () => {
    const { onApply } = setupPanel(httpNode());
    await flush();
    await choose('方法', 'POST');
    expect(lastCall(onApply)).toEqual(op(['method'], 'POST'));
    typeTemplate(NODE_ID, '/config/url', 'https://api.example.com');
    expect(lastCall(onApply)).toEqual(op(['url'], 'https://api.example.com'));
    expect(inputOf('超时（毫秒）')?.getAttribute('aria-valuemin')).toBe(
      String(HTTP_TIMEOUT_MIN_MS),
    );
    changeNumber('超时（毫秒）', String(TIMEOUT_MS));
    expect(lastCall(onApply)).toEqual(op(['timeout_ms'], TIMEOUT_MS));
  });

  it('a placeholder in the host is marked at once', async () => {
    setupPanel(httpNode({ url: 'https://{{#start.host#}}/orders' }));
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/url')).toBe('协议、主机和端口不能含变量');
    });
    leaveUrl();
    await flush();
    expect(checkHttpTarget).not.toHaveBeenCalled();
  });

  it('checks the target when the url loses focus', async () => {
    checkHttpTarget.mockResolvedValue({ allowed: false, code: 'HTTP_TARGET_NOT_ALLOWED' });
    setupPanel(httpNode({ url: URL }));
    await flush();
    leaveUrl();
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/url')).toBe('地址不在允许访问的范围内');
    });
    expect(checkHttpTarget).toHaveBeenCalledWith(
      AGENT_ID,
      { url: URL, credential_id: null },
      expect.any(AbortSignal),
    );
    leaveUrl();
    await flush();
    expect(checkHttpTarget).toHaveBeenCalledTimes(1);
  });

  it('picks a credential and shows an origin mismatch under it', async () => {
    const { onApply, props } = setupPanel(httpNode({ url: URL }));
    await flush();
    await choose('认证', `${API_KEY.name}${API_KEY.allowed_origin}`);
    expect(lastCall(onApply)).toEqual(op(['auth'], { kind: 'credential', credential_id: 'c1' }));
    checkHttpTarget.mockResolvedValue({ allowed: false, code: 'CREDENTIAL_ORIGIN_MISMATCH' });
    props.node = httpNode({ url: URL, auth: { kind: 'credential', credential_id: 'c1' } });
    await vi.waitFor(() => {
      expect(fieldError(NODE_ID, '/config/auth/credential_id')).toBe(
        '凭据的目标地址和请求地址不一致',
      );
    });
    expect(fieldError(NODE_ID, '/config/url')).toBe('');
    expect(lastCall(checkHttpTarget)).toBe(AGENT_ID);
    expect(checkHttpTarget.mock.calls.at(-1)?.[1]).toEqual({ url: URL, credential_id: 'c1' });
  });

  it('opens the credential manager from the auth dropdown', async () => {
    setupPanel(httpNode());
    await flush();
    const select = inputOf('认证');
    select?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
    await flush();
    findByText('管理凭据', 'button')?.click();
    await vi.waitFor(() => {
      expect(lastDialog()?.querySelector('.el-dialog__title')?.textContent).toBe('管理凭据');
    });
  });

  it('edits query params and headers row by row', async () => {
    const headers = [{ name: 'X-Trace', value: '' }];
    const { onApply } = setupPanel(httpNode({ headers }));
    await flush();
    const [addQuery] = [...document.querySelectorAll<HTMLButtonElement>('button')].filter(
      (button) => button.textContent?.trim() === '添加',
    );
    addQuery?.click();
    expect(lastCall(onApply)).toEqual(op(['query'], [{ name: '', value: '' }]));
    typeInto(inputOf('名称')!, 'X-Request');
    expect(lastCall(onApply)).toEqual(op(['headers', 0, 'name'], 'X-Request'));
    typeTemplate(NODE_ID, '/config/headers/0/value', 'abc');
    expect(lastCall(onApply)).toEqual(op(['headers', 0, 'value'], 'abc'));
    document.querySelector<HTMLButtonElement>('button[aria-label="删除"]')?.click();
    expect(lastCall(onApply)).toEqual(op(['headers'], []));
  });

  it('stops adding pairs at the limit', async () => {
    const query = Array.from({ length: HTTP_PAIRS_MAX }, (_, index) => ({
      name: `q${index}`,
      value: '',
    }));
    setupPanel(httpNode({ query }));
    await flush();
    const adds = [...document.querySelectorAll<HTMLButtonElement>('button')].filter(
      (button) => button.textContent?.trim() === '添加',
    );
    expect(adds.map((button) => button.disabled)).toEqual([true, false]);
  });

  it('switches the body kind and edits its content', async () => {
    const { onApply, props } = setupPanel(httpNode());
    await flush();
    chooseBody('JSON');
    expect(lastCall(onApply)).toEqual(op(['body', 'kind'], 'json'));
    props.node = httpNode({ body: { kind: 'json', content: '', form: [] } });
    await flush();
    typeTemplate(NODE_ID, '/config/body/content', '{}');
    expect(lastCall(onApply)).toEqual(op(['body', 'content'], '{}'));
    props.node = httpNode({ body: { kind: 'form', content: '', form: [] } });
    await flush();
    const add = [...document.querySelectorAll<HTMLButtonElement>('button')].filter(
      (button) => button.textContent?.trim() === '添加',
    );
    add.at(-1)?.click();
    expect(lastCall(onApply)).toEqual(op(['body', 'form'], [{ name: '', value: '' }]));
  });

  it('timeout goes back to the default when cleared', async () => {
    const { onApply } = setupPanel(httpNode({ timeout_ms: TIMEOUT_MS }));
    await flush();
    changeNumber('超时（毫秒）', '');
    expect(lastCall(onApply)).toEqual(op(['timeout_ms'], HTTP_TIMEOUT_DEFAULT_MS));
  });

  it('shows issues under their fields', async () => {
    const paths = [
      '/config/method',
      '/config/url',
      '/config/query/0/name',
      '/config/headers/0/value',
      '/config/body/content',
      '/config/auth/credential_id',
      '/config/timeout_ms',
    ];
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    const node = httpNode({
      query: [{ name: '', value: '' }],
      headers: [{ name: 'X-A', value: '' }],
      body: { kind: 'text', content: '', form: [] },
    });
    setupPanel(node, { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual(
        paths.map(() => '必填项未填写'),
      );
    });
  });

  it('read-only panel cannot be edited, emits nothing and checks nothing', async () => {
    const node = httpNode({ url: URL, query: [{ name: 'a', value: '' }] });
    const { root, onApply, props } = setupPanel(node, { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    changeNumber('超时（毫秒）', String(TIMEOUT_MS));
    typeTemplate(NODE_ID, '/config/url', 'x');
    props.node = httpNode({ url: URL, auth: { kind: 'credential', credential_id: 'c1' } });
    leaveUrl();
    await flush();
    expect(onApply).not.toHaveBeenCalled();
    expect(checkHttpTarget).not.toHaveBeenCalled();
  });
});
