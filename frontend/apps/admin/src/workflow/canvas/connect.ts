import type { IsValidConnection } from '@xyflow/vue';
import { connectionIssue } from '../dsl/connect';
import type { Graph } from '../dsl/types';

/**
 * 画布上的连线检查（admin-agent-v1.md 第 4.6 节）：规则在 dsl/connect.ts（和后端共用样例），这里转出，
 * 再包成 <VueFlow :is-valid-connection> 要的函数。不合法时 Vue Flow 不给出口加 valid 类，线连不上，不弹提示。
 */
export { type Connection, connectionIssue } from '../dsl/connect';

/** Vue Flow 传来的：拖出来的新线是 Connection，已有的线是带 id 的 Edge */
type Candidate = Parameters<IsValidConnection>[0];

/**
 * 给 <VueFlow :is-valid-connection>。Vue Flow 每次换上 :edges 时也拿它查一遍已有的线，查不过的不画：
 * 已有的线（带 id）一律放行，只查拖出来的新线。graph 取当前的图，没有图时什么都连不上。
 */
export function connectionValidator(graph: () => Graph | null): IsValidConnection {
  return (candidate: Candidate) => {
    if ('id' in candidate && typeof candidate.id === 'string') {
      return true;
    }
    const current = graph();
    return current !== null && connectionIssue(current, candidate) === null;
  };
}
