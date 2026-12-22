import { afterEach, describe, expect, it } from 'vitest';
import { nextTick } from 'vue';
import {
  EXPAND_EVENT,
  expandAround,
  findFieldElement,
  focusFieldIn,
  focusTarget,
  revealField,
} from './fieldFocus';

function render(html: string): HTMLElement {
  const root = document.createElement('div');
  root.innerHTML = html;
  document.body.append(root);
  return root;
}

const FORM = `
  <div data-collapse="advanced">
    <div data-collapse="retrievalOptions">
      <div id="top-n" data-issue-node="agent" data-issue-path="/config/knowledge/options/top_n">
        <input disabled /><input id="top-n-input" />
      </div>
    </div>
  </div>
  <div id="kbs" data-issue-node="agent" data-issue-path="/config/knowledge/kb_ids"><button id="kb-button"></button></div>
  <div id="inputs" data-issue-node="start" data-issue-path="/config/inputs"></div>
  <div id="limit" data-issue-node="" data-issue-path="/limits/timeout_seconds"><textarea disabled></textarea></div>
`;

describe('fieldFocus', () => {
  afterEach(() => {
    document.body.innerHTML = '';
  });

  it('finds the field by node id and pointer, falling back to the closest enclosing field', () => {
    const root = render(FORM);
    expect(findFieldElement(root, 'agent', '/config/knowledge/kb_ids')?.id).toBe('kbs');
    expect(findFieldElement(root, 'agent', '/config/knowledge/kb_ids/3')?.id).toBe('kbs');
    expect(findFieldElement(root, 'start', '/config/inputs/2/name')?.id).toBe('inputs');
    expect(findFieldElement(root, null, '/limits/timeout_seconds')?.id).toBe('limit');
  });

  it('does not match other nodes, empty paths, or just /config', () => {
    const root = render(FORM);
    expect(findFieldElement(root, 'llm', '/config/knowledge/kb_ids')).toBeNull();
    expect(findFieldElement(root, 'agent', null)).toBeNull();
    expect(findFieldElement(root, 'agent', '/config/model/model_or_route')).toBeNull();
    expect(findFieldElement(root, 'agent', '/limits/timeout_seconds')).toBeNull();
  });

  it('asks the collapses around a field to expand, from inside out', () => {
    const root = render(FORM);
    const expanded: string[] = [];
    root.querySelectorAll('[data-collapse]').forEach((item) => {
      item.addEventListener(EXPAND_EVENT, () =>
        expanded.push(item.getAttribute('data-collapse') ?? ''),
      );
    });
    const field = findFieldElement(root, 'agent', '/config/knowledge/options/top_n');
    if (field) {
      expandAround(field);
    }
    expect(expanded).toEqual(['retrievalOptions', 'advanced']);
  });

  it('focuses a field in a root after the collapses open, and reports a miss', async () => {
    const root = render(FORM);
    expect(focusFieldIn(root, 'agent', '/config/knowledge/options/top_n')).toBe(true);
    await nextTick();
    expect(document.activeElement?.id).toBe('top-n-input');
    expect(focusFieldIn(root, 'llm', '/config/prompt')).toBe(false);
    expect(focusFieldIn(null, 'agent', '/config/knowledge/kb_ids')).toBe(false);
  });

  it('focuses the first enabled control, and nothing when all are disabled', () => {
    const root = render(FORM);
    const topN = root.querySelector<HTMLElement>('#top-n');
    const limit = root.querySelector<HTMLElement>('#limit');
    expect(topN && focusTarget(topN)?.id).toBe('top-n-input');
    expect(limit && focusTarget(limit)).toBeNull();
    if (topN) {
      revealField(topN);
    }
    expect(document.activeElement?.id).toBe('top-n-input');
  });
});
