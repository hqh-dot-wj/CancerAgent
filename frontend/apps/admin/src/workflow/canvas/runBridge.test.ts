import { describe, expect, it, vi } from 'vitest';
import { ref } from 'vue';
import { createRunBridge, type RunActions } from './runBridge';

function actions(canTest = true, canRunFrom = true): RunActions {
  return {
    testNode: vi.fn(),
    runFrom: vi.fn(),
    canTest: ref(canTest),
    canRunFrom: ref(canRunFrom),
  };
}

describe('run bridge', () => {
  it('does nothing until the debug panel registers', () => {
    const onAction = vi.fn();
    const bridge = createRunBridge({ onAction });

    bridge.testNode('llm_1');
    bridge.runFrom('llm_1');

    expect(bridge.canTest.value).toBe(false);
    expect(bridge.canRunFrom.value).toBe(false);
    expect(onAction).not.toHaveBeenCalled();
  });

  it('forwards the actions it allows and opens the panel first', () => {
    const onAction = vi.fn();
    const bridge = createRunBridge({ onAction });
    const registered = actions(true, false);
    bridge.register(registered);

    bridge.testNode('llm_1');
    bridge.runFrom('llm_1');

    expect(registered.testNode).toHaveBeenCalledWith('llm_1');
    expect(registered.runFrom).not.toHaveBeenCalled();
    expect(onAction).toHaveBeenCalledTimes(1);
  });

  it('keeps the latest registration when an earlier one unregisters', () => {
    const bridge = createRunBridge();
    const first = actions();
    const second = actions();
    const unregisterFirst = bridge.register(first);
    const unregisterSecond = bridge.register(second);

    unregisterFirst();
    bridge.testNode('kb');
    expect(second.testNode).toHaveBeenCalledWith('kb');

    unregisterSecond();
    expect(bridge.canTest.value).toBe(false);
  });

  it('holds the view the debug panel shows', () => {
    const bridge = createRunBridge();
    const view = { runId: 'r1', baseRunId: null, nodes: new Map() };

    bridge.setView(view);
    expect(bridge.view.value).toBe(view);

    bridge.setView(null);
    expect(bridge.view.value).toBeNull();
  });
});
