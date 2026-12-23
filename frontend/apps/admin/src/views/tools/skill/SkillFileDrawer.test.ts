import { afterEach, expect, it, vi } from 'vitest';
import { getSkillFile } from '@/api/packages';
import { mount, unmountAll } from '@/testing';
import SkillFileDrawer from './SkillFileDrawer.vue';

vi.mock('@/api/packages', async (original) => ({
  ...(await original<typeof import('@/api/packages')>()),
  getSkillFile: vi.fn(),
}));

afterEach(() => {
  unmountAll();
  vi.clearAllMocks();
});

it('shows the source as it is and marks characters that cannot be seen', async () => {
  const text = 'if role == "admin":\n\tallow()  # 仅管理员';
  vi.mocked(getSkillFile).mockResolvedValue({
    path: 'scripts/check.py',
    size: 60,
    is_text: true,
    text: `${text}\u202e`,
    truncated: false,
  });
  mount(SkillFileDrawer, { modelValue: true, toolId: 't1', path: 'scripts/check.py' });
  const shown = await vi.waitFor(() => {
    const element = document.querySelector('.skill-file__text');
    expect(element).not.toBeNull();
    return element!;
  });
  expect(shown.textContent).toBe(`${text}\\u202e`);
  expect(shown.querySelector('mark')?.textContent).toBe('\\u202e');
});
