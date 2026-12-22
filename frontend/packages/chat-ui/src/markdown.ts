import MarkdownIt, { type Token } from 'markdown-it';
import { createTextVNode, defineComponent, h, type VNode } from 'vue';

/**
 * 回答、人工输入的 content 按不可信内容渲染（admin-agent-v1.md 第 0 节「Markdown」）：
 * markdown-it 只做解析，token 直接拼成 VNode，不经 HTML 字符串，文字都是 Vue 建的文本节点。
 * - html: false：原始 HTML 当文本显示，不生效；
 * - 不渲染图片：外链图片一显示就会发请求，被注入的内容能借网址把对话里的数据带出去；
 *   关掉以后 ![说明](网址) 成了一个链接，点了才打开；
 * - breaks：单个换行就换行，模型的回答和人工输入的说明常这么写；
 * - linkify 只认带协议的网址，免得把 report.py 这类文件名认成链接。
 * 属性只走白名单：a 的 href（另加 rel）、ol 的 start、表格单元格的对齐、代码块的语言 class，别的一律不带。
 */
const md = new MarkdownIt({ html: false, breaks: true, linkify: true }).disable('image');
md.linkify.set({ fuzzyLink: false });

type Child = VNode | string;
type Attrs = Record<string, unknown>;

interface ElementSpec {
  readonly tag: string;
  readonly attrs: Attrs | null;
}

interface Frame {
  /** null 是透明层：children 就是上一层的数组，里面的内容直接进上一层 */
  readonly tag: string | null;
  readonly attrs: Attrs | null;
  readonly children: Child[];
  readonly parent: Frame | null;
}

type ElementRule = (token: Token) => ElementSpec | null;
type LeafRule = (token: Token, out: Child[]) => void;

const HEADINGS = new Set(['h1', 'h2', 'h3', 'h4', 'h5', 'h6']);
// markdown-it 的表格对齐写成 style="text-align:left" 这样；只认这三种，别的 style 不要
const CELL_ALIGN = /^text-align:(left|center|right)$/;
// 代码块语言只认字母、数字和 _ + -，拼成 language-xx；带引号、尖括号的整个不要
const LANGUAGE = /^[A-Za-z0-9_+-]+$/;
// validateLink 已去掉 javascript:、vbscript:、file:、data:（图片除外）；这里再按白名单收一遍：
// 带协议的只认 http、https、mailto，没有协议的（相对地址、#锚点）照常
const SAFE_SCHEMES = new Set(['http', 'https', 'mailto']);
const SCHEME = /^([a-z][a-z0-9+.-]*):/i;
// 浏览器解析网址前会去掉空白和控制字符，带这些字符的协议判断不准，整个不要
const SPACE_OR_CONTROL = /[\s\p{Cc}]/u;

function plain(tag: string): ElementRule {
  return () => ({ tag, attrs: null });
}

function heading(token: Token): ElementSpec | null {
  return HEADINGS.has(token.tag) ? { tag: token.tag, attrs: null } : null;
}

function listStart(token: Token): ElementSpec {
  const start = token.attrGet('start');
  return { tag: 'ol', attrs: Number.isSafeInteger(start) ? { start } : null };
}

function cell(tag: 'th' | 'td'): ElementRule {
  return (token) => {
    const align = CELL_ALIGN.exec(String(token.attrGet('style')))?.[1];
    return { tag, attrs: align === undefined ? null : { style: { textAlign: align } } };
  };
}

function link(token: Token): ElementSpec | null {
  const href = token.attrGet('href');
  if (typeof href !== 'string' || SPACE_OR_CONTROL.test(href)) {
    return null;
  }
  const scheme = SCHEME.exec(href)?.[1]?.toLowerCase();
  if (scheme !== undefined && !SAFE_SCHEMES.has(scheme)) {
    return null;
  }
  return { tag: 'a', attrs: { href, rel: 'noopener noreferrer' } };
}

/** 开标签 → 元素；不在表里的（未知类型）、规则返回 null 的（如不安全的链接）都按透明层处理 */
const ELEMENTS: ReadonlyMap<string, ElementRule> = new Map<string, ElementRule>([
  ['paragraph_open', plain('p')],
  ['heading_open', heading],
  ['blockquote_open', plain('blockquote')],
  ['bullet_list_open', plain('ul')],
  ['ordered_list_open', listStart],
  ['list_item_open', plain('li')],
  ['table_open', plain('table')],
  ['thead_open', plain('thead')],
  ['tbody_open', plain('tbody')],
  ['tr_open', plain('tr')],
  ['th_open', cell('th')],
  ['td_open', cell('td')],
  ['em_open', plain('em')],
  ['strong_open', plain('strong')],
  ['s_open', plain('s')],
  ['link_open', link],
]);

function pushText(out: Child[], text: string): void {
  if (text !== '') {
    out.push(text);
  }
}

function codeBlock(content: string, info: string): VNode {
  const language = md.utils.unescapeAll(info).trim().split(/\s+/)[0] ?? '';
  const attrs = LANGUAGE.test(language) ? { class: `language-${language}` } : null;
  return h('pre', [h('code', attrs, content)]);
}

function lineBreak(_token: Token, out: Child[]): void {
  out.push(h('br'));
}

const LEAVES: ReadonlyMap<string, LeafRule> = new Map<string, LeafRule>([
  ['inline', (token, out) => walk(token.children ?? [], out)],
  ['text', (token, out) => pushText(out, token.content)],
  ['code_inline', (token, out) => out.push(h('code', token.content))],
  ['softbreak', lineBreak],
  ['hardbreak', lineBreak],
  ['hr', (_token, out) => out.push(h('hr'))],
  ['fence', (token, out) => out.push(codeBlock(token.content, token.info))],
  ['code_block', (token, out) => out.push(codeBlock(token.content, ''))],
]);

/** 不认识的 token 不吞：有子 token 就往下渲染，没有就把 content 当纯文本 */
function emitLeaf(token: Token, out: Child[]): void {
  const rule = LEAVES.get(token.type);
  if (rule !== undefined) {
    rule(token, out);
  } else if (token.children !== null && token.children.length > 0) {
    walk(token.children, out);
  } else {
    pushText(out, token.content);
  }
}

function openFrame(token: Token, parent: Frame): Frame {
  // 紧凑列表里的段落是 hidden，只留内容
  const element = token.hidden ? null : (ELEMENTS.get(token.type)?.(token) ?? null);
  if (element === null) {
    pushText(parent.children, token.content);
    return { tag: null, attrs: null, children: parent.children, parent };
  }
  return { ...element, children: [], parent };
}

/** 收起最内层，回到上一层；根没有上一层，多出来的闭标签直接忽略 */
function closeFrame(frame: Frame): Frame {
  const { parent } = frame;
  if (parent === null) {
    return frame;
  }
  if (frame.tag !== null) {
    parent.children.push(h(frame.tag, frame.attrs, frame.children));
  }
  return parent;
}

function walk(tokens: readonly Token[], out: Child[]): void {
  const root: Frame = { tag: null, attrs: null, children: out, parent: null };
  let top = root;
  for (const token of tokens) {
    if (token.nesting === 1) {
      top = openFrame(token, top);
    } else if (token.nesting === -1) {
      top = closeFrame(top);
    } else {
      emitLeaf(token, top.children);
    }
  }
  while (top.parent !== null) {
    top = closeFrame(top);
  }
}

/** md.parse 出来的 token 拼成 VNode；单独导出给测试，用手工改过的 token 验证白名单 */
export function renderTokens(tokens: readonly Token[]): VNode[] {
  const out: Child[] = [];
  walk(tokens, out);
  return out.map((child) => (typeof child === 'string' ? createTextVNode(child) : child));
}

export function renderMarkdownVNodes(text: string): VNode[] {
  return renderTokens(md.parse(text, {}));
}

/** 根是一个 div：class 落在它上面，父组件 scoped 样式里的 :deep(...) 照常作用到里面的元素 */
export const MarkdownContent = defineComponent({
  name: 'MarkdownContent',
  props: {
    text: { type: String, required: true },
  },
  setup(props) {
    return () => h('div', renderMarkdownVNodes(props.text));
  },
});
