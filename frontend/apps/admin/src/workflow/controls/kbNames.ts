import { ProblemDetailError } from '@agent-platform/api-client';
import { type MaybeRefOrGetter, reactive, toValue, watch } from 'vue';
import { getKnowledgeBase, type KnowledgeBaseOut } from '@/api/knowledge';

/**
 * 画布卡片上的知识库名（admin-agent-v1.md 第 4.4 节）：草稿里只存了 id，每张卡片不各发请求。
 *
 * - 全应用共用一份缓存，同一个 id 只查一次；同一轮里各张卡片要的 id 合并、去重后一起查
 *   （知识库没有按 id 批量取的接口，逐个 GET、并行发）；
 * - 选知识库的下拉搜到、取到的库也记进来（rememberKnowledgeBases），刚选上的库不用再查；
 * - 接口拒绝的（删了、看不到）记为 null，以后不再查；网络失败不缓存，下次再要时重查；
 * - 没查到或还在查时 kbNameOf 返回 id 本身（同 KnowledgeBaseSelect 取不到时显示 ID）。
 */

type MaybeId = string | null | undefined;

const known = reactive(new Map<string, string | null>());
const queued = new Set<string>();
const inFlight = new Set<string>();
let flushScheduled = false;

/** 一个库的名字；接口拒绝时为 null，网络失败时为 undefined（不缓存） */
async function resolveName(id: string): Promise<string | null | undefined> {
  try {
    const kb = await getKnowledgeBase(id);
    return kb.name;
  } catch (error) {
    return error instanceof ProblemDetailError ? null : undefined;
  }
}

async function resolveBatch(ids: readonly string[]): Promise<void> {
  const names = await Promise.all(ids.map(resolveName));
  ids.forEach((id, index) => {
    const name = names[index];
    if (name !== undefined) {
      known.set(id, name);
    }
    inFlight.delete(id);
  });
}

function flushQueue(): void {
  flushScheduled = false;
  const ids = [...queued];
  queued.clear();
  void resolveBatch(ids);
}

/** 登记要显示的 id：已知的、正在查的跳过，其余在本轮微任务末尾一起查 */
export function requestKbNames(ids: Iterable<MaybeId>): void {
  for (const id of ids) {
    if (id && !known.has(id) && !inFlight.has(id)) {
      queued.add(id);
      inFlight.add(id);
    }
  }
  if (queued.size > 0 && !flushScheduled) {
    flushScheduled = true;
    queueMicrotask(flushQueue);
  }
}

/** 知识库名；没查到、查不到或还在查时返回 id */
export function kbNameOf(id: string): string {
  return known.get(id) ?? id;
}

/** 别处已经拿到的库（下拉的搜索结果等）记进缓存 */
export function rememberKnowledgeBases(kbs: Iterable<Pick<KnowledgeBaseOut, 'id' | 'name'>>): void {
  for (const kb of kbs) {
    known.set(kb.id, kb.name);
  }
}

/**
 * 传入要显示的 id（ref 或 getter），变化时自动登记；返回取名字的函数。
 * @example const { nameOf } = useKbNames(() => props.node.config?.kb_ids ?? [])
 */
export function useKbNames(ids: MaybeRefOrGetter<readonly MaybeId[]>) {
  watch(() => toValue(ids), requestKbNames, { immediate: true });
  return { nameOf: kbNameOf };
}

/** 只给测试用：清空缓存和排队 */
export function resetKbNames(): void {
  known.clear();
  queued.clear();
  inFlight.clear();
  flushScheduled = false;
}
