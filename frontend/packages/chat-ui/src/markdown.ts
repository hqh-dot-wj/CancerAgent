import MarkdownIt, { type Token } from 'markdown-it';
import { createTextVNode, defineComponent, h, type PropType, type VNode } from 'vue';

/**
 * 回答、人工输入的 content，还有包的 README，都按不可信内容渲染（admin-agent-v1.md 第 0 节「Markdown」，
 * store-v1.md 7.7）：markdown-it 只做解析，token 直接拼成 VNode，不经 HTML 字符串，文字都是 Vue 建的文本节点。
 * - html: false：原始 HTML 当文本显示，不生效；
 * - 不渲染图片：外链图片一显示就会发请求，被注入的内容能借网址把页面里的数据带出去；
 * - linkify 只认带协议的网址，免得把 report.py 这类文件名认成链接。
 * 属性只走白名单：a 的 href（另加 rel、target）、ol 的 start、表格单元格的对齐、代码块的语言 class，
 * 别的一律不带。
 *
 * 两种内容的写法不同，用 variant 区分：
 * - message（默认），模型的回答、人工输入的说明：单个换行就换行；图片成了一个链接，点了才打开；
 * - document，README：单个换行不换行；图片只剩替代文字；链接在新窗口打开；相对地址、#锚点 在后台没有
 *   对应的页面，只留文字。
 */
export type MarkdownVariant = 'message' | 'document';

type Parser = InstanceType<typeof MarkdownIt>;

function createParser(breaks: boolean): Parser {
  const parser = new MarkdownIt({ html: false, breaks, linkify: true });
  parser.linkify.set({ fuzzyLink: false });
  return parser;
}

// message 关掉 image 规则：![说明](网址) 里剩下的 [说明](网址) 照常是链接
const PARSERS: Readonly<Record<MarkdownVariant, Parser>> = {
  message: createParser(true).disable('image'),
  document: createParser(false),
};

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

type ElementRule = (token: Token, variant: MarkdownVariant) => ElementSpec | null;
type LeafRule = (token: Token, out: Child[], variant: MarkdownVariant) => void;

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

function link(token: Token, variant: MarkdownVariant): ElementSpec | null {
  const href = token.attrGet('href');
  if (typeof href !== 'string' || SPACE_OR_CONTROL.test(href)) {
    return null;
  }
  const scheme = SCHEME.exec(href)?.[1]?.toLowerCase();
  if (scheme !== undefined && !SAFE_SCHEMES.has(scheme)) {
    return null;
  }
  const attrs = { href, rel: 'noopener noreferrer' };
  if (variant === 'message') {
    return { tag: 'a', attrs };
  }
  return scheme === undefined ? null : { tag: 'a', attrs: { ...attrs, target: '_blank' } };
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
  const language = PARSERS.message.utils.unescapeAll(info).trim().split(/\s+/)[0] ?? '';
  const attrs = LANGUAGE.test(language) ? { class: `language-${language}` } : null;
  return h('pre', [h('code', attrs, content)]);
}

function lineBreak(_token: Token, out: Child[]): void {
  out.push(h('br'));
}

function softBreak(token: Token, out: Child[], variant: MarkdownVariant): void {
  if (variant === 'message') {
    lineBreak(token, out);
  } else {
    out.push('\n');
  }
}

/** 替代文字里也可能写了强调、链接，按规范只取文字 */
function imageText(token: Token, out: Child[]): void {
  const { renderer, options } = PARSERS.document;
  pushText(out, renderer.renderInlineAsText(token.children ?? [], options, {}));
}

const LEAVES: ReadonlyMap<string, LeafRule> = new Map<string, LeafRule>([
  ['inline', (token, out, variant) => walk(token.children ?? [], out, variant)],
  ['text', (token, out) => pushText(out, token.content)],
  ['code_inline', (token, out) => out.push(h('code', token.content))],
  ['image', imageText],
  ['softbreak', softBreak],
  ['hardbreak', lineBreak],
  ['hr', (_token, out) => out.push(h('hr'))],
  ['fence', (token, out) => out.push(codeBlock(token.content, token.info))],
  ['code_block', (token, out) => out.push(codeBlock(token.content, ''))],
]);

/** 不认识的 token 不吞：有子 token 就往下渲染，没有就把 content 当纯文本 */
function emitLeaf(token: Token, out: Child[], variant: MarkdownVariant): void {
  const rule = LEAVES.get(token.type);
  if (rule !== undefined) {
    rule(token, out, variant);
  } else if (token.children !== null && token.children.length > 0) {
    walk(token.children, out, variant);
  } else {
    pushText(out, token.content);
  }
}

function openFrame(token: Token, parent: Frame, variant: MarkdownVariant): Frame {
  // 紧凑列表里的段落是 hidden，只留内容
  const element = token.hidden ? null : (ELEMENTS.get(token.type)?.(token, variant) ?? null);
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

function walk(tokens: readonly Token[], out: Child[], variant: MarkdownVariant): void {
  const root: Frame = { tag: null, attrs: null, children: out, parent: null };
  let top = root;
  for (const token of tokens) {
    if (token.nesting === 1) {
      top = openFrame(token, top, variant);
    } else if (token.nesting === -1) {
      top = closeFrame(top);
    } else {
      emitLeaf(token, top.children, variant);
    }
  }
  while (top.parent !== null) {
    top = closeFrame(top);
  }
}

/** 解析出来的 token 拼成 VNode；单独导出给测试，用手工改过的 token 验证白名单 */
export function renderTokens(
  tokens: readonly Token[],
  variant: MarkdownVariant = 'message',
): VNode[] {
  const out: Child[] = [];
  walk(tokens, out, variant);
  return out.map((child) => (typeof child === 'string' ? createTextVNode(child) : child));
}

export function renderMarkdownVNodes(text: string, variant: MarkdownVariant = 'message'): VNode[] {
  return renderTokens(PARSERS[variant].parse(text, {}), variant);
}

/** 根是一个 div：class 落在它上面，父组件 scoped 样式里的 :deep(...) 照常作用到里面的元素 */
export const MarkdownContent = defineComponent({
  name: 'MarkdownContent',
  props: {
    text: { type: String, required: true },
    variant: { type: String as PropType<MarkdownVariant>, default: 'message' },
  },
  setup(props) {
    return () => h('div', renderMarkdownVNodes(props.text, props.variant));
  },
});
