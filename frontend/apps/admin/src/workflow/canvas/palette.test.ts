import { afterEach, describe, expect, it, vi } from 'vitest';
import { mount, unmountAll } from '@/testing';
import { sampleGraph } from '@/testing/draftEditor';
import { stubSpec } from '@/testing/vueflow';
import type { Graph } from '../dsl/types';
import { createNodeRegistry, milestoneReached } from '../nodes/registry';
import Palette from './Palette.vue';
import { PALETTE_DRAG_TYPE, paletteGroups, type PaletteOptions } from './palette';

// 里程碑写死在测试里：M2.1 时模板还没开放，到 M2.2 才有；不跟着 CURRENT_MILESTONE 推进变
const registry = createNodeRegistry([
  stubSpec('start', { singleton: true, allowInContainer: false }),
  stubSpec('agent'),
  stubSpec('answer', { kinds: ['chat'], allowInContainer: false }),
  stubSpec('end', { kinds: ['task'], singleton: true, allowInContainer: false }),
  stubSpec('if_else'),
  stubSpec('question_classifier', { allowInContainer: false }),
  stubSpec('template', { milestone: 'M2.2' }),
]);

const FIRST: PaletteOptions = { milestone: 'M2.1' };

function names(groups: ReturnType<typeof paletteGroups>) {
  return groups.map((group) => [group.name, group.specs.map((spec) => spec.type)]);
}

describe('paletteGroups', () => {
  it('lists what this kind can use by milestone, in palette order; start is already there', () => {
    const chat = sampleGraph('chat');
    expect(names(paletteGroups(registry, chat, FIRST))).toEqual([
      ['basic', ['agent', 'answer']],
      ['logic', ['if_else', 'question_classifier']],
    ]);
    expect(names(paletteGroups(registry, chat, { milestone: 'M2.2' }))).toContainEqual([
      'transform',
      ['template'],
    ]);
  });

  it('lists nothing past the current milestone by default', () => {
    const specs = paletteGroups(registry, sampleGraph('chat')).flatMap((group) => group.specs);
    expect(specs.length).toBeGreaterThan(0);
    expect(specs.every((spec) => milestoneReached(spec.milestone))).toBe(true);
  });

  it('hides a singleton once the graph has it', () => {
    const task = sampleGraph('task');
    expect(names(paletteGroups(registry, task, FIRST))[0]).toEqual(['basic', ['agent']]);
    const withoutEnd: Graph = {
      ...task,
      nodes: (task.nodes ?? []).filter((node) => node.type !== 'end'),
    };
    expect(names(paletteGroups(registry, withoutEnd, FIRST))[0]).toEqual([
      'basic',
      ['agent', 'end'],
    ]);
  });

  it('lists only what may go into a container', () => {
    expect(
      names(paletteGroups(registry, sampleGraph('chat'), { ...FIRST, inContainer: true })),
    ).toEqual([
      ['basic', ['agent']],
      ['logic', ['if_else']],
    ]);
  });
});

describe('Palette', () => {
  afterEach(() => {
    unmountAll();
  });

  function setup() {
    const pick = vi.fn();
    const groups = paletteGroups(registry, sampleGraph('chat'), FIRST);
    return { ...mount(Palette, { groups, onPick: pick }), pick };
  }

  it('lists the groups with their node types, and picks one on click', () => {
    const { root, pick } = setup();
    const texts = (selector: string) =>
      [...root.querySelectorAll(selector)].map((item) => item.textContent?.trim());
    expect(texts('.canvas-palette__title')).toEqual(['基础', '逻辑']);
    expect(texts('.canvas-palette__name')).toEqual(['智能体', '回复', '条件分支', '问题分类']);
    root.querySelector<HTMLElement>('.canvas-palette__item[data-type="if_else"]')?.click();
    expect(pick).toHaveBeenCalledWith('if_else');
  });

  it('carries the node type when dragged onto the canvas', () => {
    const { root } = setup();
    // jsdom 没有 DataTransfer：补一个只收 setData 的
    const data = new Map<string, string>();
    const transfer = {
      effectAllowed: 'none',
      setData: (key: string, value: string) => data.set(key, value),
    };
    const event = new Event('dragstart', { bubbles: true });
    Object.defineProperty(event, 'dataTransfer', { value: transfer });
    root.querySelector('.canvas-palette__item[data-type="agent"]')?.dispatchEvent(event);
    expect(data.get(PALETTE_DRAG_TYPE)).toBe('agent');
    expect(transfer.effectAllowed).toBe('copy');
  });
});
