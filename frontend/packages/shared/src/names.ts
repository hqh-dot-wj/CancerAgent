/**
 * 名称的前端检查，口径与后端 app/iam/schemas/names.py 一致（后端照样校验，这里只为把原因提前显示在字段下）：
 * NFC 规范化、去首尾空白后，不能含控制字符（Cc）、格式字符（Cf，含零宽字符、双向控制符）、
 * 行与段分隔符（Zl、Zp）、私用区字符（Co）、单独的代理码位（Cs）；
 * 多行文本（角色描述）允许换行；拼进路径显示的名称（部门名）另外不能含斜杠及形似斜杠的字符。
 */

/** invisible：含不可见字符或控制字符；slash：部门名含斜杠或形似斜杠的字符 */
export type NameIssue = 'invisible' | 'slash';

export interface NameRuleOptions {
  /** 多行文本（如角色描述）：允许换行，\r\n、\r 按 \n 算 */
  multiline?: boolean;
  /** 会拼进「 / 」路径显示的名称（部门名）：不能含斜杠 */
  path?: boolean;
}

const INVISIBLE = /[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Co}\p{Cs}]/u;
// 斜杠与形似斜杠的字符：全角斜杠、分数斜线、除号斜线、大斜线、制表符斜线
const SLASHES = /[/\uFF0F\u2044\u2215\u29F8\u2571]/u;
const CARRIAGE_RETURNS = /\r\n?/g;
const LINE_BREAK = '\n';
// Python str.strip() 去掉的空白（str.isspace()）。不用 String.prototype.trim：它还会去掉首尾的
// U+FEFF（后端不去，按格式字符拒绝），却留下 U+001C–U+001F、U+0085（后端会去掉）
const PYTHON_WHITESPACE =
  '[\\t\\n\\v\\f\\r\\x1c-\\x20\\x85\\xa0\\u1680\\u2000-\\u200a\\u2028\\u2029\\u202f\\u205f\\u3000]';
const EDGE_WHITESPACE = new RegExp(`^${PYTHON_WHITESPACE}+|${PYTHON_WHITESPACE}+$`, 'gu');

/** 后端会存的样子：NFC、（多行时）统一换行、按 Python 的口径去首尾空白 */
function normalized(value: string, multiline: boolean): string {
  const text = value.normalize('NFC');
  return (multiline ? text.replace(CARRIAGE_RETURNS, LINE_BREAK) : text).replace(
    EDGE_WHITESPACE,
    '',
  );
}

/**
 * 名称有什么问题；没有问题时为 null。不可见字符优先于斜杠（后端先查前者）。
 * @example nameIssue('研发/平台', { path: true }) // 'slash'
 */
export function nameIssue(value: string, options: NameRuleOptions = {}): NameIssue | null {
  const multiline = options.multiline === true;
  const text = normalized(value, multiline);
  if (INVISIBLE.test(multiline ? text.replaceAll(LINE_BREAK, '') : text)) {
    return 'invisible';
  }
  return options.path === true && SLASHES.test(text) ? 'slash' : null;
}
