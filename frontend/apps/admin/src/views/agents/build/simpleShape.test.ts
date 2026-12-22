import { describe, expect, it } from 'vitest';
import { sampleGraph } from '@/testing/draftEditor';
import {
  agentNodeOf,
  type AgentKnowledge,
  knowledgeBasesOp,
  noHitPolicyOp,
  noHitTextOf,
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
