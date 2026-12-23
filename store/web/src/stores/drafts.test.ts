import { createPinia, setActivePinia } from 'pinia';
import { beforeEach, describe, expect, it } from 'vitest';
import { watchEffect } from 'vue';
import { ADMIN, REVIEWER } from '@/testing';
import { useDraftStore } from './drafts';
import { useSessionStore } from './session';

const KEY = 'review:ver_0001';
const blank = () => ({ comment: '' });

beforeEach(() => {
  setActivePinia(createPinia());
  useSessionStore().me = REVIEWER;
});

describe('草稿', () => {
  it('按对象记着，再取还是同一份；改了界面跟着变', () => {
    const drafts = useDraftStore();
    const draft = drafts.open(KEY, blank);
    let shown = '';
    watchEffect(() => (shown = draft.comment), { flush: 'sync' });
    drafts.open(KEY, blank).comment = '写到一半';
    expect(shown).toBe('写到一半');
    expect(drafts.open('review:ver_0002', blank).comment).toBe('');
  });

  it('提交成功的只清那一个；退出的全清', () => {
    const drafts = useDraftStore();
    drafts.open(KEY, blank).comment = '第一个';
    drafts.open('review:ver_0002', blank).comment = '第二个';
    drafts.drop(KEY);
    expect(drafts.open(KEY, blank).comment).toBe('');
    expect(drafts.open('review:ver_0002', blank).comment).toBe('第二个');
    drafts.clear();
    expect(drafts.open('review:ver_0002', blank).comment).toBe('');
  });

  it('同一个人重新登录还在；换了人就清掉，再换回来也没有了', () => {
    const drafts = useDraftStore();
    const session = useSessionStore();
    drafts.open(KEY, blank).comment = '写到一半';
    session.me = null;
    session.me = { ...REVIEWER };
    expect(drafts.open(KEY, blank).comment).toBe('写到一半');
    session.me = ADMIN;
    expect(drafts.open(KEY, blank).comment).toBe('');
    session.me = REVIEWER;
    expect(drafts.open(KEY, blank).comment).toBe('');
  });
});
