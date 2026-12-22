import { describe, expect, it } from 'vitest';
import { stubSpec } from '@/testing/vueflow';
import { createNodeRegistry } from '../nodes/registry';
import { nodeMenuActions, runActions } from './menuActions';

const registry = createNodeRegistry([
  stubSpec('start', { singleton: true, allowInContainer: false }),
  stubSpec('agent'),
  stubSpec('answer', { kinds: ['chat'], allowInContainer: false }),
  stubSpec('end', { kinds: ['task'], singleton: true, allowInContainer: false }),
  stubSpec('if_else'),
]);

describe('nodeMenuActions', () => {
  const run = { canTest: true, canRunFrom: true };
  const agent = registry.lookup('agent');

  it('offers test and run-from only with a bridge that allows them', () => {
    const input = { type: 'agent', spec: agent, editable: true };
    expect(nodeMenuActions({ ...input, run })).toEqual(['test', 'runFrom', 'duplicate', 'delete']);
    expect(nodeMenuActions({ ...input, run: null })).toEqual(['duplicate', 'delete']);
    expect(runActions({ ...input, run: { canTest: false, canRunFrom: true } })).toEqual([
      'runFrom',
    ]);
  });

  it('never tests or deletes the start node, and copies no singleton', () => {
    const start = { type: 'start', spec: registry.lookup('start'), editable: true, run };
    expect(nodeMenuActions(start)).toEqual(['runFrom']);
    const end = { type: 'end', spec: registry.lookup('end'), editable: true, run: null };
    expect(nodeMenuActions(end)).toEqual(['delete']);
  });

  it('only deletes an unregistered node, and does nothing read-only', () => {
    const unregistered = { type: 'llm', spec: registry.lookup('llm'), editable: true, run };
    expect(nodeMenuActions(unregistered)).toEqual(['delete']);
    expect(nodeMenuActions({ type: 'agent', spec: agent, editable: false, run: null })).toEqual([]);
  });
});
