import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { nextTick } from 'vue';
import type { GrantListOut, GrantOut } from '@/api/grants';
import { ME_ID, mount as mountWith, probeTableColumns, unmountAll } from '@/testing';
import ResourceGrantPanel from './ResourceGrantPanel.vue';

const BASE = '/api/admin/v1/iam/resources/knowledge_base/kb1';
const ME = ME_ID;

type Who = [GrantOut['subject']['subject_type'], string, string];

function grant(
  [subject_type, subject_id, name]: Who,
  level: GrantOut['level'],
  flags: Partial<Pick<GrantOut, 'editable' | 'removable'>> = {},
): GrantOut {
  return {
    subject: { subject_type, subject_id, name, detail: null },
    level,
    granted_by: { id: 'u-owner', username: 'owner', display_name: '王五' },
    granted_at: '2026-12-01T08:00:00Z',
    editable: true,
    removable: true,
    ...flags,
  };
}

function grants(overrides: Partial<GrantListOut> = {}): GrantListOut {
  return {
    resource: { resource_type: 'knowledge_base', resource_id: 'kb1', name: '制度库' },
    owner: { id: 'u-owner', username: 'owner', display_name: '王五' },
    my_actions: ['view', 'grant', 'transfer'],
    grantable_levels: [1, 2, 3, 4],
    can_grant_everyone: true,
    items: [
      grant(['everyone', '*', '全员'], 1),
      grant(['group', 'g-1', '研发部'], 3),
      grant(['user', ME, '我自己'], 4, { removable: false }),
    ],
    ...overrides,
  };
}

function json(body: unknown, status = 200): Response {
  const type = status < 400 ? 'application/json' : 'application/problem+json';
  return new Response(JSON.stringify(body), { status, headers: { 'content-type': type } });
}

let fetchMock: ReturnType<typeof vi.fn<typeof fetch>>;
let listBody: GrantListOut | Response;

function calls(): string[] {
  return fetchMock.mock.calls.map(([input, init]) => `${init?.method ?? 'GET'} ${String(input)}`);
}

async function mount(permissions: string[], readonly = false): Promise<HTMLElement> {
  const props = { resourceType: 'knowledge_base', resourceId: 'kb1', readonly };
  const el = mountWith(ResourceGrantPanel, props, { permissions }).root;
  // 加载中只有遮罩，没有文字
  await vi.waitFor(() => expect(el.textContent?.trim()).not.toBe(''));
  await nextTick();
  return el;
}

function buttons(root: ParentNode, text: string): HTMLButtonElement[] {
  return [...root.querySelectorAll('button')].filter((b) => b.textContent?.trim() === text);
}

async function confirmBox(): Promise<string> {
  const box = await vi.waitFor(() => {
    const found = document.querySelector('.el-message-box');
    expect(found).not.toBeNull();
    return found as HTMLElement;
  });
  const text = box.querySelector('.el-message-box__message')?.textContent ?? '';
  // 确认按钮在取消后面；危险操作时它是红色的，不能按 --primary 找
  [...box.querySelectorAll<HTMLButtonElement>('.el-message-box__btns button')].at(-1)?.click();
  return text;
}

function optionsNamed(text: string): HTMLElement[] {
  return [...document.querySelectorAll<HTMLElement>('.el-select-dropdown__item')].filter(
    (item) => item.textContent?.trim() === text,
  );
}

describe('ResourceGrantPanel', () => {
  beforeEach(() => {
    listBody = grants();
    fetchMock = vi.fn<typeof fetch>(async (_input, init) => {
      const method = init?.method ?? 'GET';
      if (method === 'GET') {
        return listBody instanceof Response ? listBody : json(listBody);
      }
      return method === 'PUT'
        ? json(grant(['everyone', '*', '全员'], 2))
        : new Response(null, { status: 204 });
    });
    vi.stubGlobal('fetch', fetchMock);
  });

  afterEach(() => {
    unmountAll();
    vi.unstubAllGlobals();
  });

  it('shows the owner, the grants and every control for a full granter', async () => {
    const el = await mount(['iam.directory.read']);
    const text = el.textContent ?? '';

    expect(text).toContain('所有者');
    expect(text).toContain('王五');
    expect(text).toContain('研发部');
    expect(text).toContain('2026');
    expect(buttons(el, '转移')).toHaveLength(1);
    expect(buttons(el, '添加')).toHaveLength(1);
    // 我自己那一行不能移除
    expect(buttons(el, '移除')).toHaveLength(2);
  });

  it('renders without missing translations', async () => {
    const warn = vi.spyOn(console, 'warn').mockImplementation(() => {});
    listBody = grants({
      items: [grant(['user', 'u-2', '张三'], 2, { editable: false, removable: false })],
    });
    await mount(['iam.directory.read']);

    const missing = warn.mock.calls.filter(([message]) => String(message).includes('Not found'));
    expect(missing).toEqual([]);
    warn.mockRestore();
  });

  it('keeps editing and removing without the directory, but cannot pick new people', async () => {
    const el = await mount([]);

    expect(buttons(el, '转移')).toHaveLength(0);
    expect(buttons(el, '添加')).toHaveLength(0);
    expect(buttons(el, '移除')).toHaveLength(2);
    expect(el.querySelectorAll('.level-select')).toHaveLength(3);
  });

  it('shows levels as text when nothing is editable and hides the owner for ownerless types', async () => {
    listBody = grants({
      owner: null,
      my_actions: ['view'],
      grantable_levels: [],
      items: [grant(['user', 'u-2', '张三'], 2, { editable: false, removable: false })],
    });
    const el = await mount(['iam.directory.read']);

    expect(el.textContent).not.toContain('所有者');
    expect(el.textContent).toContain('使用');
    expect(el.querySelectorAll('.level-select')).toHaveLength(0);
    expect(el.textContent).not.toContain('操作');
  });

  it('shows the denied state once when the list is forbidden', async () => {
    listBody = json(
      { type: 'about:blank', title: 'x', status: 403, code: 'PERMISSION_DENIED' },
      403,
    );
    const el = await mount(['iam.directory.read']);

    await vi.waitFor(() => expect(el.textContent).toContain('无权查看授权'));
    expect(fetchMock).toHaveBeenCalledTimes(1);
    expect(document.querySelector('.el-message')).toBeNull();
  });

  it('warns that removing a department may affect me, then reloads', async () => {
    const el = await mount(['iam.directory.read']);
    const groupRow = [...el.querySelectorAll('tr')].find((tr) =>
      tr.textContent?.includes('研发部'),
    );
    buttons(groupRow ?? el, '移除')[0]?.click();

    const message = await confirmBox();
    expect(message).toBe(
      '将移除 研发部 的「编辑」权限。如果你在这个部门或它的下级部门中，你可能失去对这个资源的访问。',
    );
    await vi.waitFor(() => expect(calls()).toContain(`DELETE ${BASE}/grants/group/g-1`));
    await vi.waitFor(() => expect(calls().filter((c) => c.startsWith('GET'))).toHaveLength(2));
  });

  it('confirms changing the everyone level before saving it', async () => {
    listBody = grants({
      items: [
        grant(['everyone', '*', '全员'], 1),
        grant(['user', 'u-2', '张三'], 2, { editable: false }),
      ],
    });
    const el = await mount([]);

    const option = [...document.querySelectorAll('.el-select-dropdown__item')].find(
      (item) => item.textContent?.trim() === '使用',
    );
    expect(option).toBeDefined();
    (option as HTMLElement).click();

    expect(await confirmBox()).toBe('组织内所有人都将获得「使用」权限。');
    await vi.waitFor(() => expect(calls()).toContain(`PUT ${BASE}/grants`));
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      subject_type: 'everyone',
      subject_id: '*',
      level: 2,
    });
    await vi.waitFor(() => expect(calls().filter((c) => c.startsWith('GET'))).toHaveLength(2));
    expect(el.textContent).toContain('全员');
  });

  it('keeps the old level when the change is cancelled', async () => {
    listBody = grants({ items: [grant(['group', 'g-1', '研发部'], 3)] });
    const el = await mount([]);

    optionsNamed('查看')[0]?.click();
    const box = await vi.waitFor(() => {
      const found = document.querySelector('.el-message-box');
      expect(found).not.toBeNull();
      return found as HTMLElement;
    });
    expect(box.textContent).toContain('如果你在这个部门或它的下级部门中');
    box.querySelector<HTMLButtonElement>('.el-message-box__btns button')?.click();

    await vi.waitFor(() => expect(document.querySelector('.el-message-box')).toBeNull());
    expect(calls().some((call) => call.startsWith('PUT'))).toBe(false);
    const input = el.querySelector('.level-select .el-select__selected-item:not(.is-hidden)');
    expect(input?.textContent?.trim()).toBe('编辑');
  });

  it('confirms granting to everyone', async () => {
    listBody = grants({ items: [] });
    const el = await mount(['iam.directory.read']);

    optionsNamed('全员')[0]?.click();
    await vi.waitFor(() => expect(buttons(el, '添加')[0]?.disabled).toBe(false));
    buttons(el, '添加')[0]?.click();

    expect(await confirmBox()).toBe('组织内所有人都将获得「查看」权限。');
    await vi.waitFor(() => expect(calls()).toContain(`PUT ${BASE}/grants`));
    const put = fetchMock.mock.calls.find(([, init]) => init?.method === 'PUT');
    expect(JSON.parse(String(put?.[1]?.body))).toEqual({
      subject_type: 'everyone',
      subject_id: '*',
      level: 1,
    });
  });

  it('only shows the grants when read-only, as while the resource is being deleted', async () => {
    const el = await mount(['iam.directory.read'], true);

    expect(el.textContent).toContain('研发部');
    expect(el.textContent).toContain('王五');
    expect(buttons(el, '转移')).toHaveLength(0);
    expect(buttons(el, '添加')).toHaveLength(0);
    expect(buttons(el, '移除')).toHaveLength(0);
    expect(el.querySelectorAll('.level-select')).toHaveLength(0);
    expect(el.textContent).toContain('编辑');
  });

  it('renders every column for a row without fields', async () => {
    await mount(['iam.directory.read']);

    const probe = probeTableColumns();
    expect(probe.failures).toEqual([]);
    expect(probe.probed).toBeGreaterThan(0);
  });
});
