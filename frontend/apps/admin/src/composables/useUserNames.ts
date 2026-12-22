import { reactive, toValue, watch, type MaybeRefOrGetter } from 'vue';
import { resolveUserNames, USER_NAMES_BATCH_MAX, type UserNameOut } from '@/api/directory';

type MaybeId = string | null | undefined;

/**
 * 上传人、创建人、提交人等只存了用户 id 的地方显示姓名（knowledge-admin-v2.md 第 2.5 节）。
 *
 * - 全应用共用一份缓存：同一个 id 只查一次；同一轮里各组件要的 id 合并、去重，按 100 个一批查；
 * - 查不到（已删除、id 不对）记为 null，以后也不再查；请求失败不缓存，下次再要时重查；
 * - 没查到或还在查时 nameOf 返回 id 本身。
 */
const known = reactive(new Map<string, UserNameOut | null>());
const queued = new Set<string>();
const inFlight = new Set<string>();
let flushScheduled = false;

async function resolveBatch(ids: string[]): Promise<void> {
  try {
    const found = await resolveUserNames(ids);
    const byId = new Map(found.map((user) => [user.id, user]));
    for (const id of ids) {
      known.set(id, byId.get(id) ?? null);
    }
  } catch {
    // 失败不缓存：这次先显示 id，下次再要时重查
  } finally {
    for (const id of ids) {
      inFlight.delete(id);
    }
  }
}

function flush(): void {
  flushScheduled = false;
  const ids = [...queued];
  queued.clear();
  for (let start = 0; start < ids.length; start += USER_NAMES_BATCH_MAX) {
    void resolveBatch(ids.slice(start, start + USER_NAMES_BATCH_MAX));
  }
}

/** 登记要显示的 id：已查过、正在查的跳过，其余在本轮微任务末尾一起查 */
export function requestUserNames(ids: Iterable<MaybeId>): void {
  for (const id of ids) {
    if (id && !known.has(id) && !inFlight.has(id)) {
      queued.add(id);
      inFlight.add(id);
    }
  }
  if (queued.size > 0 && !flushScheduled) {
    flushScheduled = true;
    queueMicrotask(flush);
  }
}

/** 姓名；没查到或还在查时返回 id，id 为空时返回空串 */
export function userNameOf(id: MaybeId): string {
  if (!id) {
    return '';
  }
  return known.get(id)?.display_name ?? id;
}

/** 查到的用户（含用户名、状态）；没查到时为空 */
export function userOf(id: MaybeId): UserNameOut | null {
  return id ? (known.get(id) ?? null) : null;
}

/**
 * 传入要显示的 id（可以是 ref 或 getter），变化时自动登记；返回取姓名的函数。
 * 例：const { nameOf } = useUserNames(() => rows.value.map((row) => row.uploaded_by))
 */
export function useUserNames(ids?: MaybeRefOrGetter<readonly MaybeId[]>) {
  if (ids !== undefined) {
    watch(() => toValue(ids), requestUserNames, { immediate: true });
  }
  return { nameOf: userNameOf, userOf, request: requestUserNames };
}

/** 只给测试用：清空缓存和排队 */
export function resetUserNames(): void {
  known.clear();
  queued.clear();
  inFlight.clear();
  flushScheduled = false;
}
