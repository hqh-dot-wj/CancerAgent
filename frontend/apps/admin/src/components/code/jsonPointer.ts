import { ensureSyntaxTree, syntaxTree } from '@codemirror/language';
import type { EditorState } from '@codemirror/state';

/**
 * JSON Pointer（RFC 6901，如 /properties/text/type）在 JSON 原文里的位置：沿 CodeMirror 的 JSON
 * 语法树一段段往下走，用来把后端 issues 的 path 标进编辑器。走不下去（键不存在、下标越界、原文不合法）
 * 时停在最深的那一层。要标的一段：标量标它自己；对象、数组标它的键，没有键（根、数组的元素）时标开头的括号。
 * state 要带 JSON 语言（@codemirror/lang-json 的 json()）。
 */

type SyntaxNode = ReturnType<typeof syntaxTree>['topNode'];

export interface TextRange {
  from: number;
  to: number;
}

interface Located {
  node: SyntaxNode;
  /** 经对象的键走到这里时是那个键（PropertyName） */
  key?: SyntaxNode;
}

const VALUE_NODES: ReadonlySet<string> = new Set([
  'Object',
  'Array',
  'String',
  'Number',
  'True',
  'False',
  'Null',
]);
const CONTAINER_NODES: ReadonlySet<string> = new Set(['Object', 'Array']);
const ARRAY_INDEX = /^(0|[1-9]\d*)$/;
/** 语法树还没解析完时最多再等这么久（毫秒）；schema 都不长，一般用不着 */
const PARSE_TIMEOUT_MS = 50;

/** "/a/b~1c" → ["a", "b/c"]；"" 是整个文档；不以 / 开头的不是合法的 Pointer，当作整个文档 */
export function pointerSegments(pointer: string): string[] {
  if (!pointer.startsWith('/')) {
    return [];
  }
  return pointer
    .slice(1)
    .split('/')
    .map((segment) => segment.replace(/~1/g, '/').replace(/~0/g, '~'));
}

function valuesIn(node: SyntaxNode): SyntaxNode[] {
  const found: SyntaxNode[] = [];
  for (let child = node.firstChild; child; child = child.nextSibling) {
    if (VALUE_NODES.has(child.name)) {
      found.push(child);
    }
  }
  return found;
}

function keyText(state: EditorState, name: SyntaxNode): string | undefined {
  try {
    const value: unknown = JSON.parse(state.sliceDoc(name.from, name.to));
    return typeof value === 'string' ? value : undefined;
  } catch {
    return undefined;
  }
}

function stepInto(state: EditorState, node: SyntaxNode, segment: string): Located | undefined {
  if (node.name === 'Object') {
    const property = node.getChildren('Property').find((item) => {
      const name = item.getChild('PropertyName');
      return name !== null && keyText(state, name) === segment;
    });
    const value = property ? valuesIn(property)[0] : undefined;
    const key = property?.getChild('PropertyName') ?? undefined;
    return value ? { node: value, key } : undefined;
  }
  if (node.name === 'Array' && ARRAY_INDEX.test(segment)) {
    const item = valuesIn(node)[Number(segment)];
    return item ? { node: item } : undefined;
  }
  return undefined;
}

function rangeOf({ node, key }: Located): TextRange {
  if (!CONTAINER_NODES.has(node.name)) {
    return { from: node.from, to: node.to };
  }
  return key ? { from: key.from, to: key.to } : { from: node.from, to: node.from + 1 };
}

/** pointer 指向的一段；文档里没有值（空文档）时为 null */
export function pointerRange(state: EditorState, pointer: string): TextRange | null {
  const tree = ensureSyntaxTree(state, state.doc.length, PARSE_TIMEOUT_MS) ?? syntaxTree(state);
  const root = valuesIn(tree.topNode)[0];
  if (!root) {
    return null;
  }
  let located: Located = { node: root };
  for (const segment of pointerSegments(pointer)) {
    const next = stepInto(state, located.node, segment);
    if (!next) {
      break;
    }
    located = next;
  }
  return rangeOf(located);
}
