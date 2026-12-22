import { afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import openapiText from '../../../../../../../docs/api/openapi.json?raw';
import { findByText, flush, typeInto, unmountAll } from '@/testing';
import { newFieldDecl } from '@/workflow/controls/fieldDecl';
import {
  allDisabled,
  chainGraph,
  fieldError,
  fieldOf,
  lastCall,
  mountNode,
  stubLayout,
  typeTemplate,
} from '@/workflow/controls/nodeTesting';
import type { AnyNode, FieldDecl, Issue, NodeOf } from '@/workflow/dsl/types';
import { parameterExtractorSpec } from '.';
import ParameterExtractorCard from './ParameterExtractorCard.vue';
import ParameterExtractorPanel from './ParameterExtractorPanel.vue';
import { PARAMETERS_MAX } from './parameters';

const listUsableModels = vi.fn();
const listUsableRoutes = vi.fn();

vi.mock('@/api/modelHub', async (original) => ({
  ...(await original<typeof import('@/api/modelHub')>()),
  listUsableModels: (...args: unknown[]) => listUsableModels(...args),
  listUsableRoutes: (...args: unknown[]) => listUsableRoutes(...args),
}));

const schemas = (
  JSON.parse(openapiText) as {
    components: { schemas: Record<string, { properties: Record<string, { maxItems?: number }> }> };
  }
).components.schemas;

const NODE_ID = 'ext_1';
const START: AnyNode = { id: 'start', type: 'start', title: '', config: { inputs: [] } };

function param(name: string, extra: Partial<FieldDecl> = {}): FieldDecl {
  return { ...newFieldDecl(name, 'string'), ...extra };
}

function extractor(parameters: FieldDecl[]): NodeOf<'parameter_extractor'> {
  const config = parameterExtractorSpec.defaultConfig({ kind: 'task' });
  return { id: NODE_ID, type: 'parameter_extractor', title: '', config: { ...config, parameters } };
}

function setupPanel(node: NodeOf<'parameter_extractor'>, extra: Record<string, unknown> = {}) {
  const onApply = vi.fn();
  const graph = chainGraph('task', [START, node]);
  const mounted = mountNode(ParameterExtractorPanel, {
    graph,
    node,
    disabled: false,
    onApply,
    ...extra,
  });
  return { ...mounted, onApply };
}

function inputs(root: HTMLElement, label: string): HTMLInputElement[] {
  return [...root.querySelectorAll<HTMLInputElement>(`input[aria-label="${label}"]`)];
}

async function typeOptions(root: HTMLElement): Promise<string[]> {
  const input = inputs(root, '类型')[0];
  input?.closest('.el-select')?.querySelector<HTMLElement>('.el-select__wrapper')?.click();
  await flush();
  const list = document.getElementById(input?.getAttribute('aria-controls') ?? '');
  const items = [...(list?.querySelectorAll<HTMLElement>('.el-select-dropdown__item') ?? [])];
  return items.map((item) => item.textContent?.trim() ?? '');
}

function configOp(path: readonly (string | number)[], value: unknown) {
  return { type: 'node.config', nodeId: NODE_ID, path, value };
}

describe('parameter_extractor node', () => {
  beforeAll(() => {
    stubLayout();
  });

  beforeEach(() => {
    listUsableModels.mockResolvedValue([]);
    listUsableRoutes.mockResolvedValue([]);
  });

  afterEach(() => {
    unmountAll();
    vi.clearAllMocks();
  });

  it('caps the parameters like the DSL schema', () => {
    expect(PARAMETERS_MAX).toBe(schemas.ParameterExtractorConfig?.properties.parameters?.maxItems);
  });

  it('outputs every named parameter, then missing', () => {
    const config = extractor([param('city'), param(''), param('days', { type: 'number' })]).config!;
    expect(parameterExtractorSpec.outputs(config, { kind: 'task' })).toEqual([
      { name: 'city', type: 'string' },
      { name: 'days', type: 'number' },
      { name: 'missing', type: 'array[string]' },
    ]);
  });

  it('card lists the parameter names', async () => {
    const node = extractor([param('city'), param(''), param('days')]);
    const { root } = mountNode(ParameterExtractorCard, { node, kind: 'task' });
    await flush();
    const tags = [...root.querySelectorAll('.summary-tags__tag')].map((tag) => tag.textContent);
    expect(tags.map((tag) => tag?.trim())).toEqual(['city', 'days']);
  });

  it('panel edits the query and the instruction by path', async () => {
    const { onApply } = setupPanel(extractor([param('city')]));
    await flush();
    typeTemplate(NODE_ID, '/config/query', '去');
    expect(lastCall(onApply)).toEqual(configOp(['query'], '去'));
    typeTemplate(NODE_ID, '/config/instruction', '城市');
    expect(lastCall(onApply)).toEqual(configOp(['instruction'], '城市'));
    expect(fieldOf(NODE_ID, '/config/model/model_or_route')).not.toBeNull();
  });

  it('panel edits parameters under config.parameters', async () => {
    const city = param('city');
    const { root, onApply } = setupPanel(extractor([city]));
    await flush();
    typeInto(inputs(root, '名字')[0]!, 'town');
    expect(lastCall(onApply)).toEqual(configOp(['parameters', 0, 'name'], 'town'));
    findByText('添加', 'button', root)?.click();
    expect(lastCall(onApply)).toEqual(
      configOp(['parameters'], [city, newFieldDecl('param_1', 'string')]),
    );
  });

  it('keeps at least one parameter', async () => {
    const { root, props, onApply } = setupPanel(extractor([param('city')]));
    await flush();
    const remove = () => [...root.querySelectorAll<HTMLButtonElement>('button[aria-label="删除"]')];
    expect(remove().map((button) => button.disabled)).toEqual([true]);
    remove()[0]?.click();
    expect(onApply).not.toHaveBeenCalled();
    props.node = extractor([param('city'), param('days')]);
    await flush();
    remove()[1]?.click();
    expect(lastCall(onApply)).toEqual(configOp(['parameters'], [param('city')]));
  });

  it('offers only the parameter types', async () => {
    const { root } = setupPanel(extractor([param('city')]));
    await flush();
    expect(await typeOptions(root)).toEqual(['文本', '数字', '布尔', '文本列表', '数字列表']);
  });

  it('marks the reserved name in place', async () => {
    const { root } = setupPanel(extractor([param('missing')]));
    await vi.waitFor(() => {
      expect(root.querySelector('.el-form-item__error')?.textContent?.trim()).toBe('保留名');
    });
  });

  it('panel shows issues under their fields', async () => {
    const paths = ['/config/query', '/config/parameters', '/config/instruction'];
    const issue = (path: string): Issue => ({
      code: 'FIELD_REQUIRED',
      level: 'error',
      message: 'x',
      node_id: NODE_ID,
      path,
    });
    setupPanel(extractor([]), { issues: paths.map(issue) });
    await vi.waitFor(() => {
      expect(paths.map((path) => fieldError(NODE_ID, path))).toEqual(
        paths.map(() => '必填项未填写'),
      );
    });
  });

  it('read-only panel cannot be edited and emits nothing', async () => {
    const { root, onApply } = setupPanel(extractor([param('city')]), { disabled: true });
    await flush();
    expect(allDisabled(root)).toBe(true);
    findByText('添加', 'button', root)?.click();
    expect(onApply).not.toHaveBeenCalled();
  });
});
