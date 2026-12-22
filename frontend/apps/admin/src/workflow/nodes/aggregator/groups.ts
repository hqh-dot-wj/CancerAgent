import { uniqueFieldName } from '../../controls/fieldDecl';
import { DEFAULT_AGGREGATOR_GROUP } from '../../dsl/nodeIo';
import type { NodeConfigOf, NodeOf, Ref as VarRef, VarType } from '../../dsl/types';

/**
 * 聚合节点的分组（agent-v1.md 第 28.1 节，后端 app/agent/dsl/nodes/aggregator.py）：
 * - 1–10 组，每组一个同名输出；默认一组 output，取第一个有值的；
 * - 每组引用 2–10 个变量，类型都要一样：第一个引用定下类型，后面的只列同类型的；
 * - 「全部收集」的输出是它的数组，所以不能收集数组类型。
 * 引用个数的下限、类型一致由发布校验查（REF_TYPE_MISMATCH 等），这里只收窄候选。纯函数，不依赖 Vue。
 */

export type AggregatorConfig = NodeConfigOf<'aggregator'>;
export type AggregatorGroup = NonNullable<AggregatorConfig['groups']>[number];
export type AggregateMode = AggregatorGroup['mode'];

/** 同后端 AGGREGATOR_GROUPS_MAX、AGGREGATOR_REFS_MAX */
export const AGGREGATOR_GROUPS_MAX = 10;
export const AGGREGATOR_REFS_MAX = 10;

export const AGGREGATE_MODES: readonly AggregateMode[] = ['first', 'all'];

/** 「全部收集」能收集的：非数组的已知类型 */
const COLLECTABLE: readonly VarType[] = ['string', 'number', 'boolean', 'object', 'file'];

/** 查一个引用的类型：不在候选里、推不出来时为 null */
export type RefTypeOf = (ref: VarRef) => VarType | null;

export function defaultGroup(): AggregatorGroup {
  return { name: DEFAULT_AGGREGATOR_GROUP, mode: 'first', refs: [] };
}

/** 缺了 groups 时同后端的默认值 */
export function groupsOf(node: NodeOf<'aggregator'>): AggregatorGroup[] {
  return node.config?.groups ?? [defaultGroup()];
}

/** 新加的一组：名字取 output_N 里没用过的 */
export function newGroup(groups: readonly AggregatorGroup[]): AggregatorGroup {
  return { name: uniqueFieldName(DEFAULT_AGGREGATOR_GROUP, groups), mode: 'first', refs: [] };
}

/**
 * 第 index 个引用能选的类型（index 等于引用个数时是新加的那个）：第一个之后的跟第一个的类型；
 * 「全部收集」不收数组。不限类型时为 undefined。
 */
export function refTypes(
  group: AggregatorGroup,
  index: number,
  typeOf: RefTypeOf,
): readonly VarType[] | undefined {
  const all = group.mode === 'all';
  const first = index > 0 ? group.refs?.[0] : undefined;
  const type = first ? typeOf(first) : null;
  if (type && (!all || COLLECTABLE.includes(type))) {
    return [type];
  }
  return all ? COLLECTABLE : undefined;
}

/** 换掉第 index 个引用；value 为 null 时删掉它 */
export function withRef(refs: readonly VarRef[], index: number, value: VarRef | null): VarRef[] {
  return value ? refs.map((ref, at) => (at === index ? value : ref)) : refs.toSpliced(index, 1);
}
