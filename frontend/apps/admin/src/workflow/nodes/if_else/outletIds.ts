import { HANDLE_OUT } from '../../dsl/nodeIo';
import type { Graph } from '../../dsl/types';

/**
 * 条件分支的分支、问题分类的类别：id 就是出口名，也是连线的 source_handle（agent-v1.md 第 2.3 节）。
 * - 新的 id 是前缀加序号（case_1、class_1），格式同后端的 HandleName（^[a-z][a-z0-9_]{0,31}$），
 *   也不会和保留的出口名（out、else、timeout、body、error）重名；
 * - 序号取这个节点里用过的同前缀 id 的最大序号加 1，不填空缺。用过的包括现有的分支或类别，以及从这个节点
 *   连出的线的出口名：删掉的分支可能还留着线，复用它的 id 会把旧线接到新出口上。
 * 问题分类也从这里取（两种节点的规则相同）。
 */

/** prefix 只用小写字母（case、class），不用转义 */
export function nextOutletId(
  graph: Graph,
  nodeId: string,
  taken: readonly string[],
  prefix: string,
): string {
  const pattern = new RegExp(`^${prefix}_(\\d+)$`);
  const handles = (graph.edges ?? [])
    .filter((edge) => edge.source === nodeId)
    .map((edge) => edge.source_handle ?? HANDLE_OUT);
  let max = 0;
  for (const id of [...taken, ...handles]) {
    const match = pattern.exec(id);
    if (match) {
      max = Math.max(max, Number(match[1]));
    }
  }
  return `${prefix}_${max + 1}`;
}

/** 把 from 处的一项挪到 to 处（上移、下移、拖动排序）；下标越界时原样复制一份 */
export function moveItem<T>(items: readonly T[], from: number, to: number): T[] {
  const copy = [...items];
  const inRange = (index: number) => index >= 0 && index < copy.length;
  if (!inRange(from) || !inRange(to) || from === to) {
    return copy;
  }
  const [moved] = copy.splice(from, 1);
  copy.splice(to, 0, moved as T);
  return copy;
}
