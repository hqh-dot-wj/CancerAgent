import { afterEach, describe, expect, it, vi } from 'vitest';
import GroupNodeActions from './GroupNodeActions.vue';
import { flush, menuItemOf, mount, unmountAll } from '@/testing';

/** 打开菜单，返回按文字取菜单项的函数 */
async function openMenu(root: HTMLElement): Promise<(text: string) => HTMLElement | undefined> {
  const trigger = root.querySelector<HTMLButtonElement>('button[aria-label="更多操作"]');
  trigger?.click();
  await flush();
  return (text) => menuItemOf(trigger, text);
}

describe('GroupNodeActions', () => {
  afterEach(unmountAll);

  it('emits the chosen command', async () => {
    const onCommand = vi.fn();
    const { root } = mount(GroupNodeActions, { deletable: true, onCommand });
    const item = await openMenu(root);

    item('新建子部门')?.click();
    item('编辑')?.click();
    item('删除')?.click();
    expect(onCommand.mock.calls).toEqual([['createChild'], ['edit'], ['delete']]);
  });

  it('greys out delete for a department that still has children or members', async () => {
    const onCommand = vi.fn();
    const { root } = mount(GroupNodeActions, { deletable: false, onCommand });
    const remove = (await openMenu(root))('删除');

    expect(remove?.getAttribute('aria-disabled')).toBe('true');
    expect(remove?.getAttribute('title')).toBe('有下级部门或成员时不能删除');
    remove?.click();
    expect(onCommand).not.toHaveBeenCalled();
  });

  it('does not let the click reach the tree node', async () => {
    const onNodeClick = vi.fn();
    const { root } = mount(GroupNodeActions, { deletable: true });
    root.addEventListener('click', onNodeClick);
    await openMenu(root);
    expect(onNodeClick).not.toHaveBeenCalled();
  });
});
