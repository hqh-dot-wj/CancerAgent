import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import {
  agentNodeOf,
  type AgentKnowledge,
  knowledgeBasesOp,
  noHitPolicyOp,
  noHitTextOf,
  skillBindingsOp,
  startNodeOf,
} from './simpleShape';

const KNOWLEDGE: AgentKnowledge = {
  kb_ids: ['kb-1'],
  query: '',
  options: { rerank: true },
  no_hit_policy: { mode: 'fixed_reply', text: '没找到' },
};

describe('simple shape helpers', () => {
  it('finds the start and agent nodes', () => {
    const graph = sampleGraph('task');
    expect(startNodeOf(graph)?.id).toBe('start');
    expect(agentNodeOf(graph)?.id).toBe('agent');
  });

  it('builds the whole knowledge block on the first base, then only changes kb_ids', () => {
    expect(knowledgeBasesOp(null, ['kb-1'])).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['knowledge'],
      value: {
        kb_ids: ['kb-1'],
        query: '',
        options: { rerank: true },
        no_hit_policy: { mode: 'fixed_reply', text: '' },
      },
    });
    expect(knowledgeBasesOp(KNOWLEDGE, ['kb-1', 'kb-2'])).toMatchObject({
      path: ['knowledge', 'kb_ids'],
      value: ['kb-1', 'kb-2'],
    });
  });

  it('drops the whole knowledge block when no base is left', () => {
    expect(knowledgeBasesOp(KNOWLEDGE, [])).toMatchObject({ path: ['knowledge'], value: null });
  });

  it('switches the harness in the same step when skills need it, never back', () => {
    const switching = [{ path: ['harness'], value: 'agent-loop/2' }];
    expect(skillBindingsOp({ harness: 'agent-loop/1' }, ['sk-1'], 'agent_2')).toEqual({
      type: 'node.config',
      nodeId: 'agent_2',
      path: ['skill_binding_ids'],
      value: ['sk-1'],
      also: switching,
    });
    expect(skillBindingsOp({ harness: 'agent-loop/2' }, ['sk-1'])).not.toHaveProperty('also');
    expect(skillBindingsOp({ harness: 'agent-loop/2' }, [])).toMatchObject({ value: [] });
    expect(skillBindingsOp({ harness: 'agent-loop/1' }, [])).not.toHaveProperty('also');
  });

  it('replaces the no-hit policy as a whole, text only for fixed replies', () => {
    expect(noHitPolicyOp('allow_model', '没找到')).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['knowledge', 'no_hit_policy'],
      value: { mode: 'allow_model' },
    });
    expect(noHitPolicyOp('fixed_reply', '没找到')).toEqual({
      type: 'node.config',
      nodeId: 'agent',
      path: ['knowledge', 'no_hit_policy'],
      value: { mode: 'fixed_reply', text: '没找到' },
    });
    expect(noHitTextOf(KNOWLEDGE.no_hit_policy)).toBe('没找到');
    expect(noHitTextOf({ mode: 'allow_model' })).toBe('');
  });
});
