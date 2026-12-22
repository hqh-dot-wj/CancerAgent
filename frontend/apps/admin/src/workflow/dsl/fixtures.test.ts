import { describe, expect, it } from 'vitest';
import '@/workflow/nodes';
import { nodeRegistry } from '../nodes/registry';
import { OPERATORS_BY_TYPE, operatorsFor, rightType } from './conditions';
import { connectionIssue } from './connect';
import { handlesOf, outputsOf } from './nodeIo';
import { availableVariables, bodyVariables, type ScopeVariable } from './scope';
import { parseTemplate, type TemplateSegment, templateRefs } from './template';
import {
  type AgentKind,
  type CompareOp,
  type Graph,
  NODE_TYPES,
  type NodeConfigOf,
  type NodeType,
  type VarType,
} from './types';

/**
 * 前后端共用的 DSL 样例（admin-agent-v1.md 第 11.4 节；结构见 docs/api/dsl-fixtures/README.md）。
 * 后端 tests/unit/test_agent_dsl_fixtures.py 跑同一组，期望是手算的，两边谁和它不一致谁改。
 * 用 import.meta.glob 读：jsdom 环境里 import.meta.url 不是 file: 地址，拼不出磁盘路径。
 */

const FIXTURES = import.meta.glob('../../../../../../docs/api/dsl-fixtures/**/*.json', {
  eager: true,
  import: 'default',
});

/** 样例目录下的文件，如 read('node-specs.json')；缺了直接失败，不跳过 */
function read<T>(name: string): T {
  const entry = Object.entries(FIXTURES).find(([path]) => path.endsWith(`/dsl-fixtures/${name}`));
  if (!entry) {
    throw new Error(`共用样例里没有 ${name}`);
  }
  return entry[1] as T;
}

interface ExpectedIssue {
  code: string;
  node_id: string | null;
}

interface GraphCase {
  name: string;
  graph: Graph;
  expected: {
    issues: ExpectedIssue[];
    variables: Record<string, unknown[]>;
    /** 带容器的样例：按容器 id 列出每轮跑完时取值的引用能用的变量（M2.4） */
    body_variables?: Record<string, unknown[]>;
  };
}

interface NodeSpecCase {
  type: NodeType;
  kind: AgentKind;
  config: NodeConfigOf<NodeType>;
  handles: string[];
  outputs: { name: string; type: VarType | null }[];
}

interface TemplateCase {
  text: string;
  segments: unknown[];
  refs: [string, string][];
}

interface OperatorRow {
  left: VarType;
  operators: { op: CompareOp; right: VarType | null }[];
}

const GRAPHS = Object.entries(FIXTURES)
  .filter(([path]) => path.includes('/dsl-fixtures/graphs/'))
  .map(([, graph]) => graph as GraphCase);

function asFixture(variable: ScopeVariable) {
  const { namespace, name, type, source, trusted } = variable;
  return { ref: [namespace, name], type, source, trusted };
}

function segmentOf(segment: TemplateSegment) {
  return segment.kind === 'text'
    ? { kind: 'text', text: segment.text }
    : { kind: 'ref', ref: [segment.namespace, segment.name], raw: segment.raw };
}

describe('shared DSL fixtures', () => {
  it('reads every fixture file', () => {
    expect(GRAPHS.length).toBeGreaterThan(0);
    expect(GRAPHS.some((item) => item.expected.body_variables !== undefined)).toBe(true);
    expect(read<unknown[]>('node-specs.json').length).toBeGreaterThan(0);
    expect(read<unknown[]>('templates.json').length).toBeGreaterThan(0);
  });

  describe.each(GRAPHS.map((item) => [item.name, item] as const))('graph %s', (_name, item) => {
    it('derives the same available variables', () => {
      const entries = Object.entries(item.expected.variables);
      expect(entries.length).toBeGreaterThan(0);
      for (const [nodeId, expected] of entries) {
        const actual = availableVariables(item.graph, nodeId).map(asFixture);
        expect(actual, nodeId).toEqual(expected);
      }
    });

    it('derives the same variables for the body of each container', () => {
      for (const [containerId, expected] of Object.entries(item.expected.body_variables ?? {})) {
        const actual = bodyVariables(item.graph, containerId).map(asFixture);
        expect(actual, containerId).toEqual(expected);
      }
    });

    it('reports only expected codes when connecting each edge', () => {
      const codes = new Set(item.expected.issues.map((issue) => issue.code));
      const edges = item.graph.edges ?? [];
      // 每条线在去掉它自己的图上重新连一次
      for (const [index, edge] of edges.entries()) {
        const rest = { ...item.graph, edges: edges.toSpliced(index, 1) };
        const connection = { ...edge, sourceHandle: edge.source_handle };
        const code = connectionIssue(rest, connection);
        if (code !== null) {
          expect([...codes], `${edge.source} -> ${edge.target}`).toContain(code);
        }
      }
    });
  });

  it('declares the same handles and outputs per node type', () => {
    for (const item of read<NodeSpecCase[]>('node-specs.json')) {
      const label = `${item.type} (${item.kind})`;
      expect(handlesOf(item.type, item.config), label).toEqual(item.handles);
      expect(outputsOf(item.type, item.config, item.kind), label).toEqual(item.outputs);
      // 已登记的节点：注册表的出口、输出和这里一致
      const spec = nodeRegistry.get(item.type);
      if (spec) {
        expect(
          spec.outlets(item.config).map((outlet) => outlet.id),
          label,
        ).toEqual(item.handles);
        expect(spec.outputs(item.config, { kind: item.kind }), label).toEqual(item.outputs);
      }
    }
  });

  it('starts registered nodes from the backend default config', () => {
    const configs = read<Record<string, unknown>>('default-configs.json');
    expect(Object.keys(configs).sort()).toEqual([...NODE_TYPES].sort());
    const specs = nodeRegistry.all();
    expect(specs.length).toBeGreaterThan(0);
    for (const spec of specs) {
      for (const kind of spec.kinds) {
        expect(spec.defaultConfig({ kind }), `${spec.type} (${kind})`).toEqual(configs[spec.type]);
      }
    }
  });

  it('splits templates into the same segments', () => {
    for (const item of read<TemplateCase[]>('templates.json')) {
      expect(parseTemplate(item.text).map(segmentOf), item.text).toEqual(item.segments);
      expect(templateRefs(item.text), item.text).toEqual(item.refs);
    }
  });

  it('offers the same operators and right types', () => {
    const rows = read<OperatorRow[]>('operators.json');
    expect(rows.map((row) => row.left).sort()).toEqual(Object.keys(OPERATORS_BY_TYPE).sort());
    for (const row of rows) {
      expect(operatorsFor(row.left), row.left).toEqual(row.operators.map((item) => item.op));
      for (const { op, right } of row.operators) {
        expect(rightType(op, row.left), `${row.left} ${op}`).toBe(right);
      }
    }
  });
});
