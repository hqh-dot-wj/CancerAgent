import { defineStore } from 'pinia';
import { reactive } from 'vue';
import { useSessionStore } from './session';

/**
 * 写到一半、还没提交的内容（审核的清单和意见、吊销的原因和说明），按对象记着：会话过期后重新登录，
 * 回到原来那一页还在。只放内存。提交成功、自己退出就清掉；换了人登录也清掉，不给他看上一个人写的。
 */
export const useDraftStore = defineStore('drafts', () => {
  const session = useSessionStore();
  const drafts = new Map<string, object>();
  /** 是谁写的 */
  let owner: string | undefined;

  function clear(): void {
    drafts.clear();
  }

  /**
   * 取一个对象的草稿，没有就用 initial 新建。拿到的直接绑到表单上，改了就是记下了。
   * @example drafts.open(`review:${version.id}`, () => ({ comment: '' }))
   */
  function open<T extends object>(key: string, initial: () => T): T {
    const { me } = session;
    if (me && me.id !== owner) {
      clear();
      owner = me.id;
    }
    const draft = drafts.get(key) ?? reactive(initial());
    drafts.set(key, draft);
    return draft as T;
  }

  /** 提交成功了，这一个不用再留 */
  function drop(key: string): void {
    drafts.delete(key);
  }

  return { open, drop, clear };
});
