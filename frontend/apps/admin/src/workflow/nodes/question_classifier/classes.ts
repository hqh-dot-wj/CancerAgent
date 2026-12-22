import type { Graph, NodeConfigOf, NodeOf } from '../../dsl/types';
import { nextOutletId } from '../if_else/outletIds';

/**
 * 问题分类的类别（agent-v1.md 第 3.2 节，后端 app/agent/dsl/nodes/question_classifier.py）：id 就是出口名，
 * 名称和描述进系统消息。2–20 个。
 */

export type QuestionClassifierConfig = NodeConfigOf<'question_classifier'>;
export type QuestionClass = NonNullable<QuestionClassifierConfig['classes']>[number];

/** 类别数：上限同后端 CLASSES_MAX，下限同结构校验的 CLASSES_MIN */
export const CLASSES_MIN = 2;
export const CLASSES_MAX = 20;
/** 同后端 LABEL_MAX_LENGTH、DESCRIPTION_MAX_LENGTH */
export const CLASS_NAME_MAX_LENGTH = 50;
export const CLASS_DESCRIPTION_MAX_LENGTH = 500;
export const CLASS_ID_PREFIX = 'class';

export function classesOf(node: NodeOf<'question_classifier'>): readonly QuestionClass[] {
  return node.config?.classes ?? [];
}

/** 新的类别：id 不和这个节点用过的重复，名称、描述留空 */
export function newClass(graph: Graph, node: NodeOf<'question_classifier'>): QuestionClass {
  const taken = classesOf(node).map((item) => item.id);
  return { id: nextOutletId(graph, node.id, taken, CLASS_ID_PREFIX), name: '', description: '' };
}
