/**
 * 组件测试共用的挂载工具（仓库没有引入 @vue/test-utils）：
 * 挂上 Pinia、i18n 和 <Can> 用的会话，按给定的权限登录后渲染组件；
 * props 是响应式的，测试里直接改字段即可触发更新。只给 *.test.ts 用。
 */
import { createAuthPlugin, type SessionMe } from '@agent-platform/auth';
import { createPinia, type Pinia, setActivePinia } from 'pinia';
import {
  type App,
  type Component,
  type ComponentInternalInstance,
  createApp,
  h,
  type InjectionKey,
  isVNode,
  nextTick,
  reactive,
} from 'vue';
import type { Router } from 'vue-router';
import { i18n } from '@/plugins/i18n';
import { type SessionStore, useSessionStore } from '@/stores/session';

/** 测试里「我」的用户 id */
export const ME_ID = 'u-me';

const POLICY_MIN_LENGTH = 15;
const POLICY_MAX_LENGTH = 128;

export interface Viewer {
  permissions?: string[];
  superAdmin?: boolean;
  /** 首次登录或密码被重置，要先改密 */
  mustChangePassword?: boolean;
}

export function makeMe(viewer: Viewer = {}): SessionMe {
  return {
    user: { id: ME_ID, username: 'me', display_name: '我', email: null },
    permissions: viewer.permissions ?? [],
    is_super_admin: viewer.superAdmin ?? false,
    must_change_password: viewer.mustChangePassword ?? false,
    password_policy: { min_length: POLICY_MIN_LENGTH, max_length: POLICY_MAX_LENGTH },
  };
}

/** 以 viewer 的身份登录（默认新建一个 Pinia 并设为当前） */
export function signIn(viewer: Viewer = {}, pinia: Pinia = createPinia()): SessionStore {
  setActivePinia(pinia);
  const session = useSessionStore(pinia);
  session.me = makeMe(viewer);
  return session;
}

export interface Mounted<P> {
  root: HTMLElement;
  /** 响应式 props：改它就会重新渲染 */
  props: P;
  session: SessionStore;
}

export interface MountOptions {
  /** 组件里用到 useRouter / useRoute 时传入，如用 createMemoryHistory 建的路由 */
  router?: Router;
  /** 应用级 provide，如 [provideFakeEditor(editor)]（testing/draftEditor.ts） */
  provide?: readonly (readonly [InjectionKey<unknown> | string, unknown])[];
}

const mountedApps: { app: App; root: HTMLElement }[] = [];

export function mount<P extends object>(
  component: Component,
  props: P,
  viewer: Viewer = {},
  options: MountOptions = {},
): Mounted<P> {
  const pinia = createPinia();
  const session = signIn(viewer, pinia);
  const state = reactive(props) as P;
  const root = document.createElement('div');
  document.body.append(root);
  // 根组件用渲染函数（函数式组件），读取响应式 props，变化时重新渲染
  const app = createApp(() => h(component, state));
  app.use(pinia);
  app.use(i18n);
  app.use(createAuthPlugin(() => session));
  if (options.router) {
    app.use(options.router);
  }
  for (const [key, value] of options.provide ?? []) {
    app.provide(key, value);
  }
  app.mount(root);
  mountedApps.push({ app, root });
  return { root, props: state, session };
}

/** afterEach 里调用：卸载全部组件，清掉弹框、消息等挂到 body 上的节点 */
export function unmountAll(): void {
  for (const { app, root } of mountedApps.splice(0)) {
    app.unmount();
    root.remove();
  }
  document.body.innerHTML = '';
}

/** 等待已发出的异步请求返回、DOM 更新 */
export async function flush(): Promise<void> {
  await new Promise((resolve) => setTimeout(resolve, 0));
  await nextTick();
}

/** 按文字找按钮或菜单项（含挂到 body 上的弹框、下拉菜单） */
export function findByText(
  text: string,
  selector = 'button, [role="menuitem"]',
  scope: ParentNode = document.body,
): HTMLElement | undefined {
  return [...scope.querySelectorAll<HTMLElement>(selector)].find(
    (element) => element.textContent?.trim() === text,
  );
}

/**
 * 下拉菜单在挂载时就渲染好（隐藏）并挂到 body 上，页面里有多个下拉时按文字会找到别人的；
 * 这里按触发按钮的 aria-controls 找到它自己的菜单项。
 */
export function menuItemOf(
  trigger: Element | null | undefined,
  text: string,
): HTMLElement | undefined {
  const menuId = trigger?.getAttribute('aria-controls');
  const menu = menuId ? document.getElementById(menuId) : null;
  return menu ? findByText(text, '[role="menuitem"]', menu) : undefined;
}

/** 给输入框填值并触发 input 事件 */
export function typeInto(input: HTMLInputElement | HTMLTextAreaElement, value: string): void {
  input.value = value;
  input.dispatchEvent(new Event('input', { bubbles: true }));
}

function collectColumns(node: unknown, found: ComponentInternalInstance[]): void {
  if (Array.isArray(node)) {
    node.forEach((child) => collectColumns(child, found));
    return;
  }
  if (!isVNode(node)) {
    return;
  }
  const { component } = node;
  if (!component) {
    collectColumns(node.children, found);
    return;
  }
  if (component.type.name === 'ElTableColumn') {
    found.push(component);
  }
  collectColumns(component.subTree, found);
}

export interface ColumnProbe {
  /** 试渲染了几列（有 default 插槽的列） */
  probed: number;
  /** 插槽抛错的列：「列标题: 错误」 */
  failures: string[];
}

/**
 * ElTableColumn 收集列定义时会拿空行（row 为 {}、$index 为 -1）调一次 default 插槽，
 * 插槽里抛的错被它吞掉，界面上看不出来。这里对已挂载组件里的每一列也这样调一次：
 * 断言 failures 为空，即插槽遇到缺字段的行也不会抛错。
 */
export function probeTableColumns(): ColumnProbe {
  const columns: ComponentInternalInstance[] = [];
  for (const { app } of mountedApps) {
    collectColumns(app._instance?.subTree, columns);
  }
  const failures: string[] = [];
  let probed = 0;
  for (const column of columns) {
    const slot = column.slots.default;
    if (!slot) {
      continue;
    }
    probed += 1;
    try {
      slot({ row: {}, column: {}, $index: -1 });
    } catch (error) {
      failures.push(`${String(column.props.label)}: ${String(error)}`);
    }
  }
  return { probed, failures };
}
