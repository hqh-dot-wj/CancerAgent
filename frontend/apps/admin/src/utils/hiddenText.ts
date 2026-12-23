/** 一段文字：照原样显示的，或者看不见的字符写成的转义 */
export interface TextPart {
  readonly text: string;
  readonly hidden: boolean;
}

/**
 * 看不见的字符：控制、格式（零宽、双向控制）、行段分隔、私用区、孤立代理，类别同后端的
 * toolhub/packages/rules/text.py，另加默认不显示的（变体选择符、填充符），它们也能藏内容。
 * 换行、制表符、表情后面的一个变体选择符、表情中间的连字符（如「👩‍💻」）本来就有用，不算。
 */
const HIDDEN =
  /(?!\n|\t|\r\n|(?<=\p{Emoji})(?:\ufe0e|\ufe0f)|(?<=\p{Extended_Pictographic}(?:\ufe0f|\p{Emoji_Modifier})?)\u200d\p{Extended_Pictographic})[\p{Cc}\p{Cf}\p{Zl}\p{Zp}\p{Co}\p{Cs}\p{Default_Ignorable_Code_Point}]/gu;
const HEX = 16;
const ESCAPE_DIGITS = 4;
const BMP_MAX = 0xffff;

/** 如 \u202e；基本平面以外的写成 \u{e0041} */
function escapeOf(char: string): string {
  const code = char.codePointAt(0) ?? 0;
  const hex = code.toString(HEX).padStart(ESCAPE_DIGITS, '0');
  return code > BMP_MAX ? `\\u{${hex}}` : `\\u${hex}`;
}

/** 按看不见的字符拆开：模型写的内容里混进这些字符时，看到的和实际执行的可能不是一回事 */
export function textParts(text: string): TextPart[] {
  const parts: TextPart[] = [];
  let from = 0;
  for (const match of text.matchAll(HIDDEN)) {
    if (match.index > from) {
      parts.push({ text: text.slice(from, match.index), hidden: false });
    }
    parts.push({ text: escapeOf(match[0]), hidden: true });
    from = match.index + match[0].length;
  }
  if (from < text.length) {
    parts.push({ text: text.slice(from), hidden: false });
  }
  return parts;
}
