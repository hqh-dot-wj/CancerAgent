import { describe, expect, it } from 'vitest';
import { defineComponent, h } from 'vue';
import { type AppLocale, i18n } from '@/plugins/i18n';
import { mount, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import { NODE_TYPES } from '../dsl/types';
import {
  COMPARE_OPS,
  type NodeNames,
  nodeHintKey,
  nodeTypeLabelKey,
  operatorLabelKey,
  outletLabelKey,
  RESERVED_OUTLETS,
  useNodeNames,
  VAR_TYPES,
  varTypeLabelKey,
} from './labels';

const LOCALES: readonly AppLocale[] = ['zh-CN', 'en'];

function missing(keys: readonly string[]): string[] {
  return LOCALES.flatMap((locale) =>
    keys.filter((key) => !i18n.global.te(key, locale)).map((key) => `${locale}: ${key}`),
  );
}

function withNames(run: (names: NodeNames) => void): void {
  mount(
    defineComponent({
      setup() {
        run(useNodeNames());
        return () => h('div');
      },
    }),
    {},
  );
  unmountAll();
}

describe('agentNodes labels', () => {
  it('has a type name and a hint for every node type', () => {
    expect(
      missing(NODE_TYPES.flatMap((type) => [nodeTypeLabelKey(type), nodeHintKey(type)])),
    ).toEqual([]);
  });

  it('has a name for every variable type, operator and reserved outlet', () => {
    expect(missing(VAR_TYPES.map(varTypeLabelKey))).toEqual([]);
    expect(missing(COMPARE_OPS.map(operatorLabelKey))).toEqual([]);
    expect(missing(RESERVED_OUTLETS.map(outletLabelKey))).toEqual([]);
  });

  it('keeps brackets out of variable type keys', () => {
    expect(varTypeLabelKey('array[string]')).toBe('agentNodes.varTypes.array_string');
    expect(varTypeLabelKey('string')).toBe('agentNodes.varTypes.string');
  });

  it('names nodes by title, then type; variable sources by group or node', () => {
    const graph = sampleGraph('chat');
    withNames((names) => {
      expect(names.nodeName({ type: 'agent', title: ' 客服 ' })).toBe('客服');
      expect(names.nodeName({ type: 'agent', title: '' })).toBe('智能体');
      expect(names.typeName('from_the_future')).toBe('from_the_future');
      expect(names.sourceName(graph, 'sys')).toBe('系统');
      expect(names.sourceName(graph, 'conv')).toBe('会话');
      expect(names.sourceName(graph, 'start')).toBe('开始');
      expect(names.sourceName(graph, 'gone')).toBe('gone');
    });
  });
});
